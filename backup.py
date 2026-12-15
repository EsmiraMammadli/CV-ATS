"""Gündəlik ehtiyat nüsxə: SQLite online backup və ya PostgreSQL pg_dump + yüklənmiş CV faylları, bir .tar.gz-də.

- Server işləyərkən təhlükəsizdir (SQLite online backup API və ya PostgreSQL pg_dump).
- BACKUP_DIR (standart: bazanın yanında `backups/`), BACKUP_KEEP_DAYS (standart 7) gündən köhnələr silinir.
  Diqqət: nüsxədə namizəd məlumatı var; silinmiş namizəd köhnə nüsxədə qalma müddəti qədər qalır. Nüsxələri qoruyun və qısa saxlayın.
- SECRET_KEY nüsxəyə daxil DEYİL (açar və məlumat bir yerdə durmasın). `.env`-də SECRET_KEY yazmısınızsa, onu ayrıca saxlayın.
  Bərpadan sonra SECRET_KEY eyni olmalıdır, yoxsa sessiyalar və təqvim bağlantıları etibarsız olur (təkrar giriş/qoşulma lazım gəlir).
- Server başqa maşına da nüsxə atmalıdırsa (məsələn rclone/rsync), BACKUP_DIR-i həmin yerə yönəldin: bu skript yalnız yerli nüsxə yaradır.

İstifadə:
    python backup.py                      # indi nüsxə al
    python backup.py restore <fayl>       # bərpa (serveri əvvəl dayandırın!)
"""
import io
from pathlib import Path
import logging
import observability
import os
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
from datetime import datetime, timezone

import db
import backup_crypto
import oracle_storage
import shutil

PREFIX = "ats-backup-"
_state = {"at": None, "ok": None, "error": ""}
_lock = threading.Lock()


def _dir() -> str:
    d = os.getenv("BACKUP_DIR") or os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), "backups")
    os.makedirs(d, exist_ok=True)
    return d


def _uploads() -> str:
    return os.getenv("UPLOAD_DIR", "uploads")


def keep_days() -> int:
    try:
        return max(1, int(os.getenv("BACKUP_KEEP_DAYS", "7")))
    except ValueError:
        return 7


def enabled() -> bool:
    return os.getenv("BACKUP_ENABLED", "1") != "0"


def run() -> str:
    """Nüsxə yaradır, köhnələri təmizləyir. Qaytarır: fayl yolu."""
    import fcntl
    import re
    directory = Path(_dir())
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        # All producers use the directory lock. A matching partial can only be abandoned.
        for partial in directory.iterdir():
            if re.fullmatch(r"ats-backup-\d{8}-\d{6}-\d{6}\.tar\.gz\.part(?:\.enc\.part)?", partial.name):
                partial.unlink()
            elif partial.is_dir() and not partial.is_symlink() and partial.name.startswith(".ats-snapshot-"):
                shutil.rmtree(partial)
        return _run_locked()
    finally:
        os.close(fd)


def _run_locked():
    with _lock:
        try:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            out = os.path.join(_dir(), f"{PREFIX}{stamp}.tar.gz")
            tmp = out + ".part"
            encryption = backup_crypto.cipher()
            if oracle_storage.enabled():
                oracle_storage.settings()
                if not encryption:
                    raise ValueError("Oracle backup requires encryption")
            offsite = os.getenv("BACKUP_OFFSITE_DIR", "").strip()
            if offsite and (not encryption or not os.path.isdir(offsite) or os.path.realpath(offsite) == os.path.realpath(_dir())):
                raise ValueError("Offsite requires encryption and a distinct existing directory")
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with tempfile.TemporaryDirectory(dir=_dir(), prefix=".ats-snapshot-") as td:
                if db.using_postgres():
                    import subprocess
                    snap = os.path.join(td, "ats.dump")
                    env = os.environ.copy()
                    subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--file", snap, db.DATABASE_URL],
                                   check=True, capture_output=True, text=True, env=env, timeout=300)
                    db_member = "ats.dump"
                else:
                    snap = os.path.join(td, "ats.db")
                    src = sqlite3.connect(db.DB_PATH, timeout=30)
                    dst = sqlite3.connect(snap)
                    try:
                        src.backup(dst)
                    finally:
                        dst.close()
                        src.close()
                    db_member = "ats.db"
                with tarfile.open(tmp, "w:gz") as tar:
                    tar.add(snap, arcname=db_member)
                    if os.path.isdir(_uploads()):
                        tar.add(_uploads(), arcname="uploads")
            os.chmod(tmp, 0o600)
            if backup_crypto.cipher():
                encrypted = tmp + '.enc.part'
                try:
                    backup_crypto.encrypt(tmp, encrypted)
                    out += '.enc'
                    os.replace(encrypted, out)
                finally:
                    for path in (tmp, encrypted):
                        if os.path.exists(path):
                            os.unlink(path)
            else:
                os.replace(tmp, out)
            offsite = os.getenv('BACKUP_OFFSITE_DIR', '').strip()
            if offsite:
                if not out.endswith('.enc'):
                    raise ValueError('Offsite backup requires encryption')
                if not os.path.isdir(offsite) or os.path.realpath(offsite) == os.path.realpath(_dir()):
                    raise ValueError('Offsite directory must exist and differ from local backup directory')
                dest = os.path.join(offsite, os.path.basename(out))
                offsite_partial = dest + '.part'
                fd = os.open(offsite_partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, 'wb') as target, open(out, 'rb') as source:
                    shutil.copyfileobj(source, target)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(offsite_partial, dest)
            if oracle_storage.enabled():
                _queue_oracle(out)
            _prune()
            _state.update(at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), ok=True, error="")
            return out
        except Exception as e:  # noqa: BLE001
            for partial in (locals().get("tmp"), locals().get("encrypted"), locals().get("offsite_partial")):
                if partial and os.path.isfile(partial):
                    os.unlink(partial)
            _state.update(at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), ok=False, error=type(e).__name__)
            logging.getLogger(__name__).error("ats_backup_failed")
            raise


def _queue_oracle(path):
    import durable

    name = oracle_storage.validate_name(os.path.basename(path))
    with db.conn() as c:
        durable.enqueue(
            c,
            "oracle-backup:" + name,
            "oracle_backup",
            {"name": name},
        )


def recover_oracle():
    """Recover encrypted archives not yet registered in the queue."""
    if not oracle_storage.enabled():
        return

    with _lock:
        for name in os.listdir(_dir()):
            try:
                oracle_storage.validate_name(name)
            except ValueError:
                continue

            path = os.path.join(_dir(), name)

            if os.path.isfile(path) and not os.path.islink(path):
                _queue_oracle(path)


def retry_oracle_failed():
    import json

    if not oracle_storage.enabled():
        raise ValueError("Oracle backup disabled")

    count = 0
    missing = 0

    with _lock:
        with db.conn() as c:
            rows = c.execute(
                "SELECT id, op_key FROM operation_queue "
                "WHERE kind='oracle_backup' AND state='failed'"
            ).fetchall()

            for row in rows:
                name = oracle_storage.validate_name(
                    row["op_key"].removeprefix("oracle-backup:")
                )

                path = os.path.join(_dir(), name)

                if not os.path.isfile(path) or os.path.islink(path):
                    missing += 1
                    continue

                count += c.execute(
                    "UPDATE operation_queue "
                    "SET state='pending', attempts=0, due=?, "
                    "error=NULL, payload=? "
                    "WHERE id=? AND state='failed'",
                    (time.time(), json.dumps({"name": name}), row["id"]),
                ).rowcount

    return {"queued": count, "missing": missing}


def oracle_status():
    if not oracle_storage.enabled():
        return {"enabled": False}

    with db.conn() as c:
        rows = c.execute(
            "SELECT state, COUNT(*) AS n FROM operation_queue "
            "WHERE kind='oracle_backup' GROUP BY state"
        ).fetchall()

    counts = {"pending": 0, "done": 0, "failed": 0}
    for row in rows:
        counts[row["state"]] = row["n"]

    with db.conn() as c:
        jobs = c.execute(
            "SELECT op_key, state, attempts, due, error "
            "FROM operation_queue WHERE kind='oracle_backup' "
            "ORDER BY id DESC LIMIT 100"
        ).fetchall()

    return {
        "enabled": True,
        **counts,
        "jobs": [
            {
                "name": r["op_key"].removeprefix("oracle-backup:"),
                "state": r["state"],
                "attempts": r["attempts"],
                "due": r["due"] if r["state"] == "pending" else None,
                "error": r["error"],
            }
            for r in jobs
        ],
    }


def _prune() -> None:
    protected = set()

    try:
        with db.conn() as c:
            rows = c.execute(
                "SELECT op_key FROM operation_queue "
                "WHERE kind='oracle_backup' AND state IN ('pending','failed')"
            ).fetchall()

            protected = {
                row["op_key"].removeprefix("oracle-backup:")
                for row in rows
            }

    except sqlite3.OperationalError as exc:
        if (
            oracle_storage.enabled()
            or db.using_postgres()
            or "no such table: operation_queue" not in str(exc)
        ):
            raise
        # Legacy standalone SQLite backup without ATS queue schema.
        protected = set()

    cutoff = time.time() - keep_days() * 86400
    for f in os.listdir(_dir()):
        if f in protected:
            continue
        p = os.path.join(_dir(), f)
        if f.startswith(PREFIX) and (f.endswith((".tar.gz", ".tar.gz.enc")) or f.endswith(".part")) and os.path.getmtime(p) < cutoff:
            os.remove(p)


def listing() -> list[dict]:
    d = _dir()
    rows = [{"name": f, "size_mb": round(os.path.getsize(os.path.join(d, f)) / 1048576, 2),
             "created": datetime.fromtimestamp(os.path.getmtime(os.path.join(d, f)), timezone.utc).strftime("%Y-%m-%d %H:%M")}
            for f in os.listdir(d) if f.startswith(PREFIX) and f.endswith((".tar.gz", ".tar.gz.enc"))]
    return sorted(rows, key=lambda r: r["name"], reverse=True)


def status() -> dict:
    last = listing()
    return {"oracle": oracle_status(), "capacity": _state.get("capacity", {}), "enabled": enabled(), "dir": _dir(), "keep_days": keep_days(), "last_run": _state["at"], "last_ok": _state["ok"],
            "last_error": _state["error"], "latest": last[0] if last else None}


def latest_age_hours() -> float | None:
    last = listing()
    if not last:
        return None
    return (time.time() - os.path.getmtime(os.path.join(_dir(), last[0]["name"]))) / 3600


def loop() -> None:
    """Başlanğıcdan 1 dəqiqə sonra və sonra hər 24 saatdan bir. Son nüsxə 20 saatdan təzədirsə, təkrar almır (tez-tez restart olanda şişməsin)."""
    time.sleep(60)
    next_backup_check = 0
    while True:
        try:
            recover_oracle()
            if time.time() >= next_backup_check:
                next_backup_check = time.time() + 3600
                try:
                    _state["capacity"] = observability.backup_capacity(_dir())
                except Exception:
                    _state["capacity"] = {"status": "unavailable"}
                    logging.getLogger(__name__).error("ats_capacity_check_failed")
                age = latest_age_hours()
                if age is None or age > 20:
                    run()
        except Exception:  # noqa: BLE001  (xəta /healthz-də görünür)
            pass
        time.sleep(60)


def restore(path: str) -> None:
    """Serveri dayandırıb çağırın. Mövcud baza və uploads ENDİ `.before-restore` kimi kənara çəkilir, silinmir."""
    if not os.path.isfile(path):
        raise SystemExit(f"Fayl tapılmadı: {path}")
    if path.endswith('.enc'):
        with tempfile.TemporaryDirectory() as td:
            plain = os.path.join(td, 'backup.tar.gz')
            backup_crypto.decrypt(path, plain)
            return restore(plain)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    with tarfile.open(path, "r:gz") as tar:
        names = tar.getnames()
        expected_db = "ats.dump" if db.using_postgres() else "ats.db"
        if expected_db not in names:
            raise SystemExit(f"Bu, uyğun ATS nüsxəsi deyil ({expected_db} yoxdur)")
        for m in tar.getmembers():  # path traversal qorunması
            if not (m.isfile() or m.isdir()):
                raise SystemExit("Unsupported backup member")
            if m.name.startswith(("/", "..")) or ".." in m.name.split("/") or not (m.name in {"ats.db", "ats.dump", "uploads"} or m.name.startswith("uploads/")):
                raise SystemExit(f"Şübhəli fayl nüsxədə: {m.name}")
        with tempfile.TemporaryDirectory() as td:
            tar.extractall(td, members=tar.getmembers(), filter="data")
            if not os.path.isfile(os.path.join(td, expected_db)):
                raise ValueError("Backup database must be a regular file")
            if not db.using_postgres():
                with sqlite3.connect(os.path.join(td, "ats.db")) as check:
                    if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("Backup database integrity check failed")
            # Stage both replacements on their destination volumes before touching live files.
            uploads = Path(_uploads()).absolute()
            uploads.parent.mkdir(parents=True, exist_ok=True)
            database = Path(db.DB_PATH).absolute()
            db_parent = uploads.parent if db.using_postgres() else database.parent
            with tempfile.TemporaryDirectory(dir=uploads.parent) as uploads_tmp, tempfile.TemporaryDirectory(dir=db_parent) as db_tmp:
                staged_uploads = Path(uploads_tmp) / "uploads"
                source_uploads = Path(td) / "uploads"
                if source_uploads.is_dir():
                    shutil.copytree(source_uploads, staged_uploads)
                else:
                    staged_uploads.mkdir()
                staged_db = Path(db_tmp) / "ats.db"
                if not db.using_postgres():
                    shutil.copyfile(Path(td) / "ats.db", staged_db)
                    staged_db.chmod(0o600)
                installed = []
                preserved = []
                def preserve(target):
                    if target.exists():
                        previous = target.with_name(target.name + f".before-restore-{stamp}")
                        os.rename(target, previous)
                        preserved.append((previous, target))
                try:
                    preserve(uploads)
                    os.replace(staged_uploads, uploads)
                    installed.append((uploads, staged_uploads))
                    if db.using_postgres():
                        import subprocess
                        subprocess.run(["pg_restore", "--single-transaction", "--clean", "--if-exists", "--no-owner",
                                        "--dbname", db.DATABASE_URL, os.path.join(td, "ats.dump")], check=True, timeout=600)
                    else:
                        for target in (database, Path(str(database) + "-wal"), Path(str(database) + "-shm")):
                            preserve(target)
                        os.replace(staged_db, database)
                except BaseException:
                    for target, staged in reversed(installed):
                        os.rename(target, staged)
                    for previous, target in reversed(preserved):
                        os.rename(previous, target)
                    raise
    print("Bərpa olundu. Əvvəlki uploads məlumatı .before-restore-* adı ilə qalıb. Serveri işə salın.")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    db.DB_PATH = os.getenv("DB_PATH", "ats.db")
    if len(sys.argv) == 4 and sys.argv[1] == "oracle-download":
        print(oracle_storage.download(sys.argv[2], sys.argv[3]))
    elif len(sys.argv) >= 3 and sys.argv[1] == "restore":
        restore(sys.argv[2])
    else:
        print(run())
