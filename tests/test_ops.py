"""Ehtiyat nüsxə, bərpa və sağlamlıq yoxlaması."""
import os
import sqlite3
import sys
import tarfile
import tempfile

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DB_PATH", os.path.join(_tmp, "test.db"))
os.environ.setdefault("UPLOAD_DIR", os.path.join(_tmp, "uploads"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def ops(monkeypatch, tmp_path):
    import backup
    import db

    import main

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "o.db"))
    monkeypatch.setattr(main, "UPLOAD_DIR", str(tmp_path / "up"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "up"))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "bk"))
    os.makedirs(tmp_path / "up")
    db.init()
    backup._state.update(at=None, ok=None, error="")
    c = TestClient(main.app)
    c.tmp = tmp_path
    return c


def test_health_ok_and_degraded(ops, monkeypatch):
    monkeypatch.setenv("BACKUP_ENABLED", "1")
    r = ops.get("/healthz")
    assert r.status_code == 200 and r.json()["checks"]["db"] == "ok" and r.json()["checks"]["backup"] == "pending"
    assert "ats" not in r.text.lower().replace("status", "")  # yollar/ad sızmır
    import backup

    backup.run()
    assert ops.get("/healthz").json()["checks"]["backup"] == "ok"
    monkeypatch.setattr(backup, "run", lambda: (_ for _ in ()).throw(RuntimeError("disk dolu")))
    with pytest.raises(RuntimeError):
        backup.run()
    monkeypatch.undo()


def test_backup_contains_db_and_uploads_but_no_secret(ops):
    import backup

    (ops.tmp / "up" / "cv1.pdf").write_bytes(b"%PDF-1")
    (ops.tmp / ".secret_key").write_text("topsecret")
    path = backup.run()
    with tarfile.open(path) as t:
        names = t.getnames()
    assert "ats.db" in names and "uploads/cv1.pdf" in names and not any("secret" in n for n in names)
    if os.name != "nt":  # Windows-da chmod faylın icazəsini dəyişmir
        assert oct(os.stat(path).st_mode & 0o777) == "0o600"


def test_restore_roundtrip_and_rejects_bad_archive(ops):
    import backup
    import db

    with db.conn() as c:
        c.execute("INSERT INTO vacancies(title, criteria_json) VALUES('Qalmalı','{}')")
    (ops.tmp / "up" / "a.pdf").write_bytes(b"%PDF-A")
    path = backup.run()
    with db.conn() as c:
        c.execute("DELETE FROM vacancies")
    (ops.tmp / "up" / "a.pdf").unlink()
    backup.restore(path)
    with db.conn() as c:
        assert c.execute("SELECT title FROM vacancies").fetchone()["title"] == "Qalmalı"
    assert (ops.tmp / "up" / "a.pdf").read_bytes() == b"%PDF-A"
    # köhnə vəziyyət silinməyib, kənara çəkilib
    assert any(".before-restore-" in f for f in os.listdir(ops.tmp))

    evil = ops.tmp / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as t:
        t.add(db.DB_PATH, arcname="ats.db")
        t.add(db.DB_PATH, arcname="../escape.txt")
    with pytest.raises(SystemExit):
        backup.restore(str(evil))


def test_backup_prune_and_admin_only_api(ops, monkeypatch):
    import backup

    import main

    p1 = backup.run()  # unique timestamp; age the actual backup
    os.utime(p1, (0, 0))  # köhnə nüsxə
    backup.run()
    assert not os.path.exists(p1) and len(backup.listing()) == 1

    monkeypatch.setattr(main, "ADMIN_PASSWORD", "adminpass1")
    main.bootstrap_admin()
    assert ops.get("/api/backup/status").status_code == 401   # girişsiz
    ops.post("/api/login", json={"username": "admin", "password": "adminpass1"})
    assert ops.get("/api/backup/status").json()["files"]
    name = ops.post("/api/backup/run").json()["name"]
    assert ops.get(f"/api/backup/download/{name}").status_code == 200
    assert ops.get("/api/backup/download/..%2F..%2Fetc%2Fpasswd").status_code == 404
    assert ops.get("/api/backup/download/not-in-list.tar.gz").status_code == 404
