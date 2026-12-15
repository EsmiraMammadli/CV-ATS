"""Read-only offline ENV validation. Prints setting NAMES only, never values.

İstifadə (serverdə):
    python3 scripts/check_config.py /path/to/.env            # hesabat; mütləq xəta varsa çıxış kodu 1
    python3 scripts/check_config.py /path/to/.env --check-hr # + aktiv HR hesabını SQLite-dan read-only yoxla
    python3 scripts/check_config.py /path/to/.env --staging  # staging private env faylı (STAGE_* açarları)

Bölmələr:
  XƏTA      - doldurulmalıdır, yoxsa deploy etmə
  BOŞ       - funksiya söndürülü qalacaq (istəyə bağlıdır)
  QƏRAR     - sahibin təsdiqi tələb olunur
  OK        - format yoxlandı (provayder autentifikasiyası ayrıca yoxlanır)
"""
import argparse
import re
import sys
from pathlib import Path
from cryptography.fernet import Fernet
from dotenv import dotenv_values

parser = argparse.ArgumentParser()
parser.add_argument("file", type=Path)
parser.add_argument("--check-hr", action="store_true", help="Read active role from local SQLite in read-only mode")
parser.add_argument("--staging", action="store_true", help="Validate a provider-staging private env file")
args = parser.parse_args()
if not args.file.is_file():
    sys.exit("ENV faylı tapılmadı")
cfg = {k: (v or "").strip() for k, v in dotenv_values(args.file, interpolate=False).items()}

errors, empty, decide, ok = [], [], [], []
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def val(key):
    return cfg.get(key, "")


def placeholder(v):
    return (not v) or v.startswith("<") or "sizin-domen.az" in v or v.upper() in ("CHANGE_ME", "TODO", "XXX")


def need(key, why):
    (errors if placeholder(val(key)) else ok).append(f"{key} — {why}")


def group(keys, label, required=False):
    """Hamısı boşdursa: funksiya söndürülü. Biri doludursa: hamısı dolu olmalıdır."""
    filled = [k for k in keys if not placeholder(val(k))]
    if not filled:
        (errors if required else empty).append(f"{', '.join(keys)} — {label}")
    elif len(filled) != len(keys):
        errors.append(f"{', '.join(k for k in keys if k not in filled)} — {label}: yarımçıq doldurulub")
    else:
        ok.append(f"{', '.join(keys)} — {label}")


def flag(key, default):
    return (val(key) or default) == "1"


if args.staging:
    need("STAGE_ADMIN_PASSWORD", "staging admin parolu")
    if len(val("STAGE_ADMIN_PASSWORD")) < 16:
        errors.append("STAGE_ADMIN_PASSWORD — ən az 16 simvol")
    need("STAGE_SECRET_KEY", "staging-ə məxsus açar")
    if not EMAIL.fullmatch(val("ATS_TEST_RECIPIENT")):
        errors.append("ATS_TEST_RECIPIENT — təsdiqlənmiş test alıcısı")
    group(["SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM"], "Brevo SMTP (test məktubları)")
    group(["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"], "Google Calendar")
    group(["MS_CLIENT_ID", "MS_CLIENT_SECRET"], "Outlook Calendar")
    group(["GEMINI_API_KEY"], "Gemini")
    group(["AZURE_DI_ENDPOINT", "AZURE_DI_KEY"], "Azure OCR")
    if val("ATS_TEST_SPEND_APPROVED") == "1":
        for k in ("ATS_TEST_PRICED_MODEL", "AI_INPUT_COST_PER_MILLION_USD", "AI_OUTPUT_COST_PER_MILLION_USD",
                  "AI_AZURE_OCR_COST_PER_1000_PAGES_USD", "ATS_TEST_MAX_INPUT_TOKENS", "ATS_TEST_MAX_OUTPUT_TOKENS"):
            need(k, "ödənişli AI testi üçün tarif/limit")
    else:
        ok.append("ATS_TEST_SPEND_APPROVED=0 — staging-də ödənişli Gemini/Azure çağırışı bloklu (gözlənilən)")
    group(["STAGE_SENTRY_DSN"], "Sentry (staging)")
else:
    # ---- 1. Əsas
    need("DOMAIN", "canlı domen")
    if placeholder(val("DOMAIN")) or val("PUBLIC_BASE_URL").rstrip("/") != "https://" + val("DOMAIN"):
        errors.append("PUBLIC_BASE_URL — https://<DOMAIN> ilə eyni olmalıdır (email linkləri və OAuth redirect)")
    else:
        ok.append("PUBLIC_BASE_URL")
    if len(val("ADMIN_PASSWORD")) < 12:
        errors.append("ADMIN_PASSWORD — ən az 12 simvol")
    else:
        ok.append("ADMIN_PASSWORD")
    if placeholder(val("SECRET_KEY")):
        decide.append("SECRET_KEY — boşdur: /data/.secret_key faylı istifadə olunur. Mövcud dəyəri DƏYİŞMƏ (OAuth tokenləri və sessiyalar ona bağlıdır)")
    else:
        ok.append("SECRET_KEY")
    if not EMAIL.fullmatch(val("ADMIN_EMAIL")):
        empty.append("ADMIN_EMAIL — kilid xəbərdarlıqları və qeydiyyat sorğuları getməyəcək")
    # ---- 2. Email
    group(["SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_FROM"], "Brevo SMTP (dəvət, Offer, Rejected, HR bildirişləri)", required=True)
    if val("SMTP_SECURITY") and val("SMTP_SECURITY") not in ("starttls", "ssl"):
        errors.append("SMTP_SECURITY — starttls və ya ssl")
    # ---- 3. AI
    group(["GEMINI_API_KEY"], "Gemini CV analizi")
    group(["AZURE_DI_ENDPOINT", "AZURE_DI_KEY"], "Azure OCR (şəkil/skan CV)")
    if not val("GEMINI_MODEL"):
        decide.append("GEMINI_MODEL — boşdur, koddakı standart model istifadə olunacaq. Tarifə uyğun model ID-ni təsdiqlə")
    # AI tarifləri yoxlanmır: xərc paneli sahibin qərarı ilə interfeysdən çıxarılıb (10.12.2026).
    # ---- 4. Təqvim və SSO
    group(["GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"], "Google Calendar")
    group(["MS_CLIENT_ID", "MS_CLIENT_SECRET"], "Outlook Calendar")
    group(["GOOGLE_SSO_CLIENT_ID", "GOOGLE_SSO_CLIENT_SECRET"], "Google ilə giriş (SSO, istəyə bağlı)")
    group(["MICROSOFT_SSO_CLIENT_ID", "MICROSOFT_SSO_CLIENT_SECRET"], "Microsoft ilə giriş (SSO, istəyə bağlı)")
    # ---- 5. Avtomatika
    if placeholder(val("AUTO_HR_USERNAME")):
        decide.append("AUTO_HR_USERNAME — boşdur: təqvimi qoşulmuş ilk HR/admin seçiləcək. Tövsiyə: hr")
    else:
        ok.append("AUTO_HR_USERNAME")
    strat = (val("AUTO_HR_STRATEGY") or "fixed").lower()
    if strat not in ("fixed", "round_robin", "least_loaded", "earliest"):
        errors.append("AUTO_HR_STRATEGY — fixed, round_robin, least_loaded və ya earliest olmalıdır")
    else:
        ok.append(f"AUTO_HR_STRATEGY={strat}")
        if strat != "fixed":
            decide.append("AUTO_HR_STRATEGY=" + strat + " — avtomatik müsahibələr bir neçə HR arasında bölünür; hər HR Hesabım bölməsində təqvimini qoşmalıdır (AUTO_HR_POOL ilə dairəni məhdudlaşdırmaq olar)")
    shared = val("SHARED_CALENDAR_USER")
    if shared and not placeholder(shared):
        decide.append(f"SHARED_CALENDAR_USER={shared} — bütün müsahibələr bir ümumi təqvimə yazılır; bu hesab Hesabım → Təqvim bölməsində şirkət təqvimini qoşmalıdır (qoşulmasa avtomatik vaxt seçimi dayanır)")
    else:
        ok.append("SHARED_CALENDAR_USER boş — hər HR öz təqvimi (köhnə davranış)")
    v = val("CALENDAR_DELETED_CHECK_MIN")
    if v and not (v.isdigit() and 0 <= int(v) <= 1440):
        errors.append("CALENDAR_DELETED_CHECK_MIN — 0–1440 arası tam ədəd olmalıdır (0 = söndürülüb)")
    for k, hi in (("HR_WEEKLY_LIMIT", 100), ("HR_BUFFER_MIN", 120)):
        v = val(k)
        if v and not (v.isdigit() and 0 <= int(v) <= hi):
            errors.append(f"{k} — 0–{hi} arası tam ədəd olmalıdır (0 = söndürülüb)")
    for k in ("INTERVIEW_DEFAULT_LOCATION", "OFFER_DEFAULT_LOCATION"):
        if not val(k):
            errors.append(f"{k} — avtomatik dəvət/Offer ünvanı boşdur (tələb: New Life Plaza)")
        else:
            ok.append(k)
    expected = {"HR_WORK_DAYS": "0,1,2,3,4", "HR_WORK_START": "09:00", "HR_WORK_END": "18:00",
                "INTERVIEW_DURATION_MIN": "45", "INTERVIEW_UTC_OFFSET": "4", "OFFER_DEADLINE_DAYS": "3",
                "OFFER_START_DAYS": "7", "OFFER_START_HOUR": "9", "AUTO_SLOT_LEAD_HOURS": "4", "AUTO_SLOT_STEP_MIN": "30"}
    for k, want in expected.items():
        have = val(k)
        if have and have != want:
            decide.append(f"{k} — tələbdəki dəyərdən fərqlidir (tələb: {want})")
    if val("AUTO_DECISIONS") not in ("0", "1"):
        decide.append("AUTO_DECISIONS — açıq yazılmayıb (tövsiyə 0: son qərar HR-dadır)")
    elif val("AUTO_DECISIONS") == "1":
        decide.append("AUTO_DECISIONS=1 — müsahibə balına görə avtomatik Offer/Rejected aktivdir. Təsdiqlədiyinə əmin ol")
    if not val("SEMANTIC_SEARCH_ENABLED") and val("GEMINI_API_KEY") and not placeholder(val("GEMINI_API_KEY")):
        decide.append("SEMANTIC_SEARCH_ENABLED — yazılmayıb; GEMINI_API_KEY olduğu üçün kod standart olaraq AKTİV sayır. Söndürmək üçün SEMANTIC_SEARCH_ENABLED=0 yazın")
    if val("SEMANTIC_SEARCH_ENABLED") == "1":
        decide.append("SEMANTIC_SEARCH_ENABLED=1 — embedding xərci və razılıq/hüquqi təsdiqdən əvvəl 0 saxla")
    # ---- 6. Backup
    if (val("BACKUP_ENABLED") or "1") == "1":
        if placeholder(val("BACKUP_ENCRYPTION_KEY")):
            errors.append("BACKUP_ENCRYPTION_KEY — gündəlik şifrəli backup üçün lazımdır (mövcud açarı dəyişmə!)")
        else:
            try:
                Fernet(val("BACKUP_ENCRYPTION_KEY").encode())
                ok.append("BACKUP_ENCRYPTION_KEY")
            except ValueError:
                errors.append("BACKUP_ENCRYPTION_KEY — format yanlışdır")
    if val("BACKUP_OCI_ENABLED") == "1":
        for k in ("BACKUP_OCI_REGION", "BACKUP_OCI_BUCKET", "BACKUP_OCI_NAMESPACE"):
            need(k, "Oracle backup")
        decide.append("BACKUP_OCI_ENABLED=1 — açarın serverdən kənar saxlanması və hüquqi razılıq təsdiqlənib?")
    else:
        empty.append("BACKUP_OCI_ENABLED=0 — Oracle-a göndəriş söndürülüb (yalnız lokal backup)")
    for k in ("BACKUP_OCI_WARN_BYTES", "BACKUP_DISK_WARN_BYTES"):
        if not val(k):
            empty.append(f"{k} — limit xəbərdarlığı söndürülüb")
    # ---- 7. Monitorinq
    group(["SENTRY_DSN"], "Sentry xəta bildirişləri")
    if (val("DATABASE_URL")):
        decide.append("DATABASE_URL — PostgreSQL aktivdir; tələb SQLite idi. Bilərəkdən seçildiyini təsdiqlə")
    if (val("QUEUE_BACKEND") or "thread") != "thread":
        decide.append("QUEUE_BACKEND — thread deyil; Redis profili ayrıca işə salınmalıdır")

if args.check_hr:
    import sqlite3
    try:
        db_path = Path(val("DB_PATH") or "/data/ats.db").resolve()
        with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as dbc:
            hr = val("AUTO_HR_USERNAME") or val("STAGE_HR_USERNAME") or "hr"
            row = dbc.execute("SELECT role FROM users WHERE lower(username)=lower(?) AND active=1", (hr,)).fetchone()
            if not row or row[0] not in ("hr", "admin"):
                errors.append("AUTO_HR_USERNAME — bazada aktiv HR/admin hesabı tapılmadı")
            else:
                ok.append(f"AUTO_HR_USERNAME — bazada aktiv, rol: {row[0]}")
    except sqlite3.Error:
        errors.append("DB_PATH — SQLite read-only açılmadı")


def show(title, items):
    if items:
        print(f"\n{title}:")
        for i in items:
            print("  - " + i)


show("XƏTA (doldurulmalıdır)", errors)
show("QƏRAR LAZIMDIR", decide)
show("BOŞ (funksiya söndürülü qalacaq)", empty)
show("OK", ok)
print("\nQeyd: yalnız parametr adları göstərilir. Provayder autentifikasiyası ayrıca yoxlanır.")
sys.exit(1 if errors else 0)
