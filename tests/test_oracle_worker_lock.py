import os
import sys
import time
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.fernet import Fernet

import db
import backup
import durable
import oracle_storage
import calsync


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "ats.db"))
    monkeypatch.setattr(db, "DATABASE_URL", "")

    values = {
        "BACKUP_DIR": str(tmp_path / "backups"),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "BACKUP_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "BACKUP_OCI_ENABLED": "1",
        "BACKUP_OCI_REGION": "test-region",
        "BACKUP_OCI_NAMESPACE": "test-namespace",
        "BACKUP_OCI_BUCKET": "test-bucket",
    }

    for key, value in values.items():
        monkeypatch.setenv(key, value)

    db.init()
    (tmp_path / "uploads").mkdir(exist_ok=True)
    return tmp_path


def test_expired_lease_cannot_duplicate_active_upload(
    isolated, monkeypatch
):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    backup.run()

    def slow_upload(path):
        calls.append(path)
        entered.set()
        assert release.wait(15)
        return {"ok": True}

    monkeypatch.setattr(oracle_storage, "upload", slow_upload)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(durable.run_once)

        try:
            assert entered.wait(10)

            with db.conn() as c:
                row = c.execute(
                    "SELECT due FROM operation_queue "
                    "WHERE kind='oracle_backup'"
                ).fetchone()

            original_due = row["due"]
            real_time = time.time

            # Simulate a worker running beyond its lease.
            monkeypatch.setattr(
                durable.time, "time",
                lambda: real_time() + 700,
            )

            second = pool.submit(durable.run_once)

            assert second.result(timeout=10) is False
            assert len(calls) == 1

            with db.conn() as c:
                row = c.execute(
                    "SELECT due FROM operation_queue "
                    "WHERE kind='oracle_backup'"
                ).fetchone()

            assert row["due"] == original_due

        finally:
            release.set()

        assert first.result(timeout=10) is True

    with db.conn() as c:
        row = c.execute(
            "SELECT state, attempts FROM operation_queue "
            "WHERE kind='oracle_backup'"
        ).fetchone()

    assert row["state"] == "done"
    assert row["attempts"] == 1


def test_calendar_continues_while_oracle_locked(
    isolated, monkeypatch
):
    import fcntl

    backup.run()
    calls = []

    monkeypatch.setattr(
        calsync, "sync_booking",
        lambda sid, strict=False: calls.append(sid),
    )

    with db.conn() as c:
        durable.enqueue(
            c, "calendar:test:123",
            "sync_booking", {"sid": 123},
        )

    path = os.path.join(
        backup._dir(), ".oracle-worker.lock"
    )

    with open(path, "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)

        assert durable.run_once() is True
        assert calls == [123]

        with db.conn() as c:
            row = c.execute(
                "SELECT state, attempts FROM operation_queue "
                "WHERE kind='oracle_backup'"
            ).fetchone()

        assert row["state"] == "pending"
        assert row["attempts"] == 0


def test_process_crash_releases_lock(
    isolated, monkeypatch
):
    backup.run()

    path = os.path.join(
        backup._dir(), ".oracle-worker.lock"
    )

    child = subprocess.Popen(
        [
            sys.executable, "-c",
            "import fcntl,sys,time;"
            "f=open(sys.argv[1],'a+b');"
            "fcntl.flock(f.fileno(),fcntl.LOCK_EX);"
            "print('LOCKED',flush=True);"
            "time.sleep(60)",
            path,
        ],
        stdout=subprocess.PIPE,
        text=True,
    )

    try:
        assert child.stdout.readline().strip() == "LOCKED"

        with db.conn() as c:
            c.execute(
                "UPDATE operation_queue SET due=? "
                "WHERE kind='oracle_backup'",
                (time.time() + 600,),
            )

        assert durable.run_once() is False

    finally:
        child.kill()
        child.wait(timeout=10)
        child.stdout.close()

    calls = []

    monkeypatch.setattr(
        oracle_storage, "upload",
        lambda path: calls.append(path),
    )

    # Lease is still active immediately after the crash.
    assert durable.run_once() is False

    # Simulate expiration of the crashed worker's lease.
    with db.conn() as c:
        c.execute(
            "UPDATE operation_queue SET due=0 "
            "WHERE kind='oracle_backup'"
        )

    assert durable.run_once() is True
    assert len(calls) == 1

    with db.conn() as c:
        row = c.execute(
            "SELECT state FROM operation_queue "
            "WHERE kind='oracle_backup'"
        ).fetchone()

    assert row["state"] == "done"
