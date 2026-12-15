"""Production yeniləmə məşqi: YENİ image daxilində, canlı məlumatın SURƏTİ üzərində işləyir.

Gözlənilən mühit (scripts/prod/rehearse.sh qurur):
  /data            - canlı /data-nın surəti (ayrıca Docker volume, canlı volume DEYİL)
  /live-backups    - canlı backup volume-u, YALNIZ OXUMA (könüllü)
  /run/cvats.env   - canlı .env, YALNIZ OXUMA
  --network none   - heç bir email/OAuth/AI/Oracle sorğusu çıxa bilməz

Yoxlayır:
  1. Surətin SQLite bütövlüyü və cədvəl sayları (köhnə sxem).
  2. Yeni kodun db.init() miqrasiyası; miqrasiyadan sonra heç bir cədvəldə sətir itmir.
  3. Namizədlərin CV fayllarının diskdə olması.
  4. Yeni tətbiq qalxır: /healthz 200, admin girişi (mümkünsə) və /api/vacancies sayı DB ilə eynidir.
  5. Mövcud ən son şifrəli backup yeni dekoderlə oxunur (köhnə Fernet və ya yeni AES-GCM).
  6. Yeni backup yaradılır, deşifrə olunur və içindəki DB bütövdür.
Heç bir məxfi dəyər çap olunmur. Çıxış kodu 0 = məşq keçdi.
"""
import glob
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

from dotenv import dotenv_values

DATA = os.environ.get("DRILL_DATA", "/data")
ENVF = os.environ.get("DRILL_ENV", "/run/cvats.env")
APP = os.environ.get("DRILL_APP", "/app")
LIVE_BK = os.environ.get("DRILL_LIVE_BACKUPS", "/live-backups")
TMPBK = os.environ.get("DRILL_TMP_BACKUPS", "/tmp/drill-backups")

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)
    return ok


cfg = {k: (v or "").strip() for k, v in dotenv_values(ENVF, interpolate=False).items()}
# Yalnız lazımi açarlar; bütün xarici xidmətlər bilərəkdən söndürülür.
for key in list(os.environ):
    if key.startswith(("SMTP_", "GOOGLE_", "MS_", "MICROSOFT_", "GEMINI_", "AZURE_", "SENTRY_", "IMAP_", "BACKUP_OCI_")):
        del os.environ[key]
os.environ.update({
    "DB_PATH": DATA + "/ats.db", "UPLOAD_DIR": DATA + "/uploads", "DATABASE_URL": "", "QUEUE_BACKEND": "thread",
    "BACKUP_DIR": TMPBK, "BACKUP_ENABLED": "0", "BACKUP_OCI_ENABLED": "0", "SENTRY_DSN": "",
    "AUTO_PLAN": "0", "AUTO_INTERVIEW_STAGE": "0", "AUTO_INTERVIEW_MAIL": "0", "AUTO_RESCHEDULE": "0",
    "SEMANTIC_SEARCH_ENABLED": "0", "COOKIE_SECURE": "0", "TRUST_PROXY": "0", "LOG_LEVEL": "WARNING",
})
for key in ("SECRET_KEY", "BACKUP_ENCRYPTION_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD", "PUBLIC_BASE_URL", "DOMAIN"):
    if cfg.get(key):
        os.environ[key] = cfg[key]
os.makedirs(TMPBK, exist_ok=True)

db_file = Path(DATA) / "ats.db"
if not check("SQLite surəti mövcuddur", db_file.is_file()):
    sys.exit(1)


def counts(path):
    with sqlite3.connect(path) as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}  # nosec B608 - names from sqlite_master


with sqlite3.connect(db_file) as c:
    check("Köhnə sxem: PRAGMA integrity_check", c.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
before = counts(db_file)
print("Cədvəl sayları (əvvəl): " + json.dumps({k: before[k] for k in sorted(before) if k in
      ("users", "vacancies", "candidates", "schedules", "offers", "calendar_links", "outbox")}), flush=True)

sys.path.insert(0, APP)
os.chdir(APP)  # main.py static/ qovluğunu nisbi yolla açır
import db  # noqa: E402

db.DB_PATH = str(db_file)
try:
    db.init()
    check("Yeni kodun miqrasiyası (db.init)", True)
except Exception as exc:  # noqa: BLE001
    check("Yeni kodun miqrasiyası (db.init)", False, type(exc).__name__)
    sys.exit(1)
after = counts(db_file)
lost = [t for t, n in before.items() if after.get(t, -1) < n]
check("Miqrasiyadan sonra heç bir cədvəldə sətir itmədi", not lost, ", ".join(lost))
with sqlite3.connect(db_file) as c:
    check("Yeni sxem: PRAGMA integrity_check", c.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    fk = c.execute("PRAGMA foreign_key_check").fetchall()
    check("PRAGMA foreign_key_check", not fk, f"{len(fk)} uyğunsuzluq" if fk else "")
    cols = [r[1] for r in c.execute("PRAGMA table_info(candidates)")]
    missing = 0
    total = 0
    if "stored_path" in cols:
        for (p,) in c.execute("SELECT stored_path FROM candidates WHERE stored_path IS NOT NULL AND stored_path<>''"):
            total += 1
            if not Path(p).is_file():
                missing += 1
    check("Namizəd CV faylları diskdədir", missing == 0, f"{total - missing}/{total}")
    vac_db = c.execute("SELECT COUNT(*) FROM vacancies").fetchone()[0]

# ---- Tətbiq qalxır (şəbəkə yoxdur, xarici xidmətlər boşdur)
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

with TestClient(main.app) as client:
    r = client.get("/healthz")
    check("/healthz", r.status_code == 200, f"HTTP {r.status_code}")
    pw = os.environ.get("ADMIN_PASSWORD", "")
    if pw:
        r = client.post("/api/login", json={"username": os.environ.get("ADMIN_USERNAME", "admin"), "password": pw})
        if r.status_code == 200:
            check("Admin girişi (.env parolu ilə)", True)
            v = client.get("/api/vacancies")
            n = len(v.json()) if v.status_code == 200 and isinstance(v.json(), list) else -1
            check("Mövcud vakansiyalar yeni versiyada görünür", n == vac_db, f"API {n} / DB {vac_db}")
        else:
            print(f"INFO admin girişi .env parolu ilə alınmadı (HTTP {r.status_code}); parol UI-dan dəyişdirilmiş ola bilər. "
                  "Vakansiyalar DB səviyyəsində sayıldı: " + str(vac_db), flush=True)

# ---- Backup dekoderi
import backup  # noqa: E402
import backup_crypto  # noqa: E402

live = sorted(glob.glob(LIVE_BK + "/ats-backup-*.enc"), key=os.path.getmtime)
if live and backup_crypto.cipher():
    try:
        backup_crypto.verify(live[-1])
        check("Mövcud ən son şifrəli backup yeni dekoderlə oxunur", True, os.path.basename(live[-1])[:40])
    except Exception as exc:  # noqa: BLE001
        check("Mövcud ən son şifrəli backup yeni dekoderlə oxunur", False, type(exc).__name__)
elif not live:
    print("INFO canlı backup qovluğunda şifrəli backup tapılmadı (yoxlama ötürüldü)", flush=True)

if backup_crypto.cipher():
    try:
        out = backup.run()
        with tempfile.TemporaryDirectory() as td:
            plain = os.path.join(td, "b.tar.gz")
            backup_crypto.decrypt(out, plain)
            with tarfile.open(plain) as tar:
                tar.extract("ats.db", td, filter="data")
            with sqlite3.connect(os.path.join(td, "ats.db")) as c:
                ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            restored = counts(os.path.join(td, "ats.db"))
        check("Yeni backup: yarat → deşifrə et → DB bütövdür", ok and restored.get("candidates") == after.get("candidates"))
    except Exception as exc:  # noqa: BLE001
        check("Yeni backup: yarat → deşifrə et → DB bütövdür", False, type(exc).__name__)
else:
    print("INFO BACKUP_ENCRYPTION_KEY yoxdur; şifrəli backup yoxlaması ötürüldü", flush=True)

failed = [n for n, ok, _ in results if not ok]
print(f"\nDRILL_RESULT={'PASSED' if not failed else 'FAILED'} ({len(results) - len(failed)}/{len(results)})")
sys.exit(1 if failed else 0)
