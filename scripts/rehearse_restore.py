"""Rollback rehearsal on new, synthetic local data. PostgreSQL target must be empty."""
import os
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cryptography.fernet import Fernet
import db
import backup

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    db.DATABASE_URL = os.environ.get("CVATS_TEST_POSTGRES_URL", "")
    db.DB_PATH = str(root / "ats.db")
    if db.DATABASE_URL:
        from urllib.parse import urlsplit
        if not db.using_postgres() or urlsplit(db.DATABASE_URL).hostname not in ("127.0.0.1", "localhost"):
            raise SystemExit("Disposable loopback PostgreSQL required")
        with db.conn() as c:
            c.execute("SELECT pg_advisory_xact_lock(8812301)")
            if c.execute("SELECT 1 FROM information_schema.tables WHERE table_schema='public' LIMIT 1").fetchone():
                raise SystemExit("Empty disposable PostgreSQL database required")
    os.environ.update(UPLOAD_DIR=str(root / "uploads"), BACKUP_DIR=str(root / "backups"),
                      BACKUP_OFFSITE_DIR="", BACKUP_OCI_ENABLED="0", BACKUP_ENCRYPTION_KEY=Fernet.generate_key().decode())
    db.init()
    with db.conn() as c:
        vid = c.execute("INSERT INTO vacancies(title,criteria_json) VALUES('before','{}')").lastrowid
        c.execute("INSERT INTO candidates(vacancy_id,filename) VALUES(?,?)",(vid,"fixture.txt"))
    uploads = Path(os.environ["UPLOAD_DIR"])
    uploads.mkdir()
    fixture = uploads / "fixture.txt"
    fixture.write_bytes(b"synthetic snapshot")
    archive = backup.run()
    with db.conn() as c:
        c.execute("UPDATE vacancies SET title='after' WHERE id=?", (vid,))
    fixture.write_bytes(b"changed")
    backup.restore(archive)
    assert fixture.read_bytes() == b"synthetic snapshot"
    with db.conn() as c:
        assert c.execute("SELECT title FROM vacancies WHERE id=?", (vid,)).fetchone()["title"] == "before"
        assert c.execute("INSERT INTO vacancies(title,criteria_json) VALUES('next','{}')").lastrowid > vid
    print("Encrypted snapshot restore, file contents and next ID verified:", "PostgreSQL" if db.DATABASE_URL else "SQLite")
