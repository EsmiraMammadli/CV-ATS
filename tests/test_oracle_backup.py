import os
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

import backup
import db
import durable
import oracle_storage


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    monkeypatch.setattr(
        db, "DB_PATH", str(tmp_path / "test.db")
    )
    monkeypatch.setattr(db, "DATABASE_URL", "")

    monkeypatch.setenv(
        "BACKUP_DIR", str(tmp_path / "backups")
    )
    monkeypatch.setenv(
        "UPLOAD_DIR", str(tmp_path / "uploads")
    )
    monkeypatch.setenv("BACKUP_OCI_ENABLED", "1")
    monkeypatch.setenv("BACKUP_OCI_REGION", "test")
    monkeypatch.setenv("BACKUP_OCI_NAMESPACE", "test")
    monkeypatch.setenv("BACKUP_OCI_BUCKET", "test")
    monkeypatch.setenv("BACKUP_OCI_RETRY_SECONDS", "60,300,900")
    monkeypatch.setenv(
        "BACKUP_ENCRYPTION_KEY",
        Fernet.generate_key().decode()
    )
    monkeypatch.delenv("BACKUP_OFFSITE_DIR", raising=False)

    Path(backup._uploads()).mkdir()
    db.init()

    return tmp_path


def queue_row():
    with db.conn() as c:
        return dict(c.execute(
            "SELECT * FROM operation_queue "
            "WHERE kind='oracle_backup' ORDER BY id DESC"
        ).fetchone())


def force_due():
    with db.conn() as c:
        c.execute(
            "UPDATE operation_queue SET due=0 "
            "WHERE kind='oracle_backup'"
        )


def test_backup_requires_encryption(cloud, monkeypatch):
    monkeypatch.delenv("BACKUP_ENCRYPTION_KEY")
    with pytest.raises(ValueError):
        backup.run()


def test_backup_creates_encrypted_archive(cloud):
    path = Path(backup.run())
    assert path.name.endswith(".tar.gz.enc")
    assert path.is_file()
    assert queue_row()["state"] == "pending"


def test_recovery_no_duplicate_queue(cloud):
    backup.run()
    backup.recover_oracle()
    backup.recover_oracle()

    with db.conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM operation_queue "
            "WHERE kind='oracle_backup'"
        ).fetchone()

    assert row["n"] == 1


def test_recover_unregistered_archive(cloud):
    path = backup.run()

    with db.conn() as c:
        c.execute("DELETE FROM operation_queue")

    backup.recover_oracle()

    assert queue_row()["state"] == "pending"
    assert Path(path).is_file()


def test_retry_then_success(cloud, monkeypatch):
    path = backup.run()
    calls = []

    def flaky(p):
        calls.append(p)
        if len(calls) == 1:
            raise TimeoutError("simulated network failure")

    monkeypatch.setattr(oracle_storage, "upload", flaky)

    assert durable.run_once()
    row = queue_row()

    assert row["state"] == "pending"
    assert row["attempts"] == 1
    assert 55 <= row["due"] - time.time() <= 61

    force_due()

    assert durable.run_once()
    assert queue_row()["state"] == "done"
    assert calls == [path, path]


def test_retry_exhaustion(cloud, monkeypatch):
    backup.run()

    def fail(path):
        raise TimeoutError("simulated failure")

    monkeypatch.setattr(oracle_storage, "upload", fail)

    for delay in (60, 300, 900):
        force_due()
        assert durable.run_once()
        row = queue_row()
        assert row["state"] == "pending"
        assert delay - 5 <= row["due"] - time.time() <= delay + 1

    force_due()
    assert durable.run_once()
    assert queue_row()["state"] == "failed"


def test_pending_archive_not_pruned(cloud):
    path = backup.run()
    os.utime(path, (0, 0))
    backup._prune()
    assert os.path.isfile(path)


def test_failed_archive_not_pruned(cloud):
    path = backup.run()

    with db.conn() as c:
        c.execute(
            "UPDATE operation_queue SET state='failed'"
        )

    os.utime(path, (0, 0))
    backup._prune()
    assert os.path.isfile(path)


def test_completed_archive_pruned(cloud):
    path = backup.run()

    with db.conn() as c:
        c.execute(
            "UPDATE operation_queue SET state='done'"
        )

    os.utime(path, (0, 0))
    backup._prune()
    assert not os.path.exists(path)


def test_invalid_archive_name():
    for name in (
        "../secret.enc",
        "plain.tar.gz",
        "/tmp/file.enc",
        "test.enc",
    ):
        with pytest.raises(ValueError):
            oracle_storage.validate_name(name)


def test_plaintext_disguised_as_encrypted(cloud):
    from cryptography.fernet import InvalidToken

    path = Path(backup._dir()) / (
        "ats-backup-20261207-100000-123456.tar.gz.enc"
    )
    path.write_bytes(b"not encrypted")

    with pytest.raises(InvalidToken):
        oracle_storage.upload(path)


def test_oracle_status(cloud):
    backup.run()

    result = backup.oracle_status()

    assert result["enabled"] is True
    assert result["pending"] == 1
    assert result["done"] == 0
    assert result["failed"] == 0


def test_disabled_oracle_no_queue(cloud, monkeypatch):
    monkeypatch.setenv("BACKUP_OCI_ENABLED", "0")
    backup.run()

    with db.conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM operation_queue "
            "WHERE kind='oracle_backup'"
        ).fetchone()

    assert row["n"] == 0
