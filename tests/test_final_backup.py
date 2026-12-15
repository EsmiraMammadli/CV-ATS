import sqlite3
import pytest
from cryptography.fernet import Fernet, InvalidToken
import backup
import db

def test_encrypted_backup_restore(tmp_path, monkeypatch):
    path = tmp_path / 'ats.db'
    monkeypatch.setattr(db, 'DB_PATH', str(path))
    monkeypatch.setattr(db, 'DATABASE_URL', '')
    monkeypatch.setenv('BACKUP_DIR', str(tmp_path / 'backups'))
    monkeypatch.setenv('UPLOAD_DIR', str(tmp_path / 'uploads'))
    monkeypatch.setenv('BACKUP_ENCRYPTION_KEY', Fernet.generate_key().decode())
    with sqlite3.connect(path) as c:
        c.execute('create table sample(x)'); c.execute('insert into sample values (42)')
    uploads = tmp_path / 'uploads'; uploads.mkdir()
    (uploads / 'sample.pdf').write_bytes(b'example CV')
    archive = backup.run()
    (uploads / 'sample.pdf').write_bytes(b'changed')
    assert archive.endswith('.enc')
    with sqlite3.connect(path) as c: c.execute('delete from sample')
    backup.restore(archive)
    assert (uploads / 'sample.pdf').read_bytes() == b'example CV'
    with sqlite3.connect(path) as c: assert c.execute('select x from sample').fetchone() == (42,)
    monkeypatch.setenv('BACKUP_ENCRYPTION_KEY', Fernet.generate_key().decode())
    with pytest.raises(InvalidToken): backup.restore(archive)

def test_invalid_key_leaves_no_plaintext(tmp_path, monkeypatch):
    monkeypatch.setenv('BACKUP_DIR', str(tmp_path / 'backups'))
    monkeypatch.setenv('BACKUP_ENCRYPTION_KEY', 'invalid')
    with pytest.raises(ValueError):
        backup.run()
    assert not list((tmp_path / 'backups').glob('*'))

def test_offsite_encrypted_copy_and_retention(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    path = tmp_path / 'ats.db'
    monkeypatch.setattr(db, 'DB_PATH', str(path))
    monkeypatch.setattr(db, 'DATABASE_URL', '')
    monkeypatch.setenv('BACKUP_DIR', str(tmp_path / 'backups'))
    monkeypatch.setenv('UPLOAD_DIR', str(tmp_path / 'uploads'))
    monkeypatch.setenv('BACKUP_ENCRYPTION_KEY', Fernet.generate_key().decode())
    offsite = tmp_path / 'remote'; offsite.mkdir()
    monkeypatch.setenv('BACKUP_OFFSITE_DIR', str(offsite))
    with sqlite3.connect(path) as c: c.execute('create table sample(x)')
    first = Path(backup.run())
    assert (offsite / first.name).read_bytes() == first.read_bytes()
    os.utime(first, (0, 0))
    second = Path(backup.run())
    assert not first.exists() and second.exists()
    assert len(backup.listing()) == 1

def test_failed_offsite_copy_cleans_partial(tmp_path, monkeypatch):
    path = tmp_path / 'ats.db'
    monkeypatch.setattr(db, 'DB_PATH', str(path))
    monkeypatch.setattr(db, 'DATABASE_URL', '')
    monkeypatch.setenv('BACKUP_DIR', str(tmp_path / 'backups'))
    monkeypatch.setenv('UPLOAD_DIR', str(tmp_path / 'uploads'))
    monkeypatch.setenv('BACKUP_ENCRYPTION_KEY', Fernet.generate_key().decode())
    offsite = tmp_path / 'remote'; offsite.mkdir()
    monkeypatch.setenv('BACKUP_OFFSITE_DIR', str(offsite))
    with sqlite3.connect(path) as c: c.execute('create table sample(x)')
    def fail(source, target):
        target.write(b'partial')
        raise OSError('storage unavailable')
    monkeypatch.setattr(backup.shutil, 'copyfileobj', fail)
    with pytest.raises(OSError): backup.run()
    assert not list(offsite.iterdir())
    assert len(list((tmp_path / 'backups').glob('*.enc'))) == 1


def test_restore_failure_preserves_current_db_and_uploads(tmp_path, monkeypatch):
    from pathlib import Path
    import os
    path = tmp_path / "ats.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(db, "DB_PATH", str(path))
    monkeypatch.setattr(db, "DATABASE_URL", "")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("UPLOAD_DIR", str(uploads))
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE sample(x)")
    archive = backup.run()
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO sample VALUES(99)")
    (uploads / "new.txt").write_text("after snapshot")
    original = os.replace
    def fail_install(src, dest):
        if Path(dest) == path:
            raise OSError("simulated destination failure")
        original(src, dest)
    monkeypatch.setattr(os, "replace", fail_install)
    with pytest.raises(OSError):
        backup.restore(archive)
    assert (uploads / "new.txt").read_text() == "after snapshot"
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT x FROM sample").fetchone()[0] == 99
