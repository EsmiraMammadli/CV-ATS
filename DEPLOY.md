# Serverə qoşmaq (qısa)

## A. Əvvəl kompüterdə (Windows) yoxla
1. `.env` faylında: GEMINI/AZURE açarları, `ADMIN_PASSWORD`, `OPEN_REGISTRATION=1`, `REGISTRATION_CODE`, `SMTP_*` (Brevo), `MAIL_FROM`, `PUBLIC_BASE_URL=http://localhost:8000`.
2. `uvicorn main:app --reload`, `http://localhost:8000` aç. Girişdə "Qeydiyyat sorğusu" linki görünməlidir.
   Görünmürsə səbəb: `OPEN_REGISTRATION=1`, `REGISTRATION_CODE` (8+ simvol) və SMTP üçünü birlikdə yoxla.
3. Test: başqa brauzerdə qeydiyyat ol -> emaildəki linki bas -> admin kimi "İstifadəçilər"dən rol seçib təsdiqlə -> həmin hesabla daxil ol.

## B. Server
1. VPS al (Ubuntu 22.04/24.04), domen al, domenin A qeydini serverin IP-sinə yönəlt.
2. Serverdə: `ufw allow 22,80,443/tcp && ufw enable`, sonra `curl -fsSL https://get.docker.com | sh`
3. Windows PowerShell-də layihəni göndər: `scp cv-ats-final-v3-fixed.zip root@SERVER_IP:/root/`
4. Serverdə: `unzip cv-ats-final-v3-fixed.zip && cd cv-ats-final`
5. `cp .env.production.example .env && nano .env` (hamısını doldur, Ctrl+O, Enter, Ctrl+X)
6. `chmod +x deploy.sh && ./deploy.sh`
7. `https://domen` aç, admin kimi daxil ol.

Yeniləmə: yeni faylları göndər, `./deploy.sh` (məlumat silinmir).

## C. Monitorinq
- UptimeRobot: uptimerobot.com -> Add monitor -> HTTP(s) -> URL: `https://domen/healthz` -> email xəbərdarlığı seç.
- Sentry: DSN `.env`-də olsa, xətalar avtomatik gedir (namizəd məlumatı göndərilmir).
- Ehtiyat nüsxə avtomatikdir. Ayda bir "Ehtiyat nüsxə" bölməsindən faylı kompüterinə yüklə, `.env` faylını da ayrıca saxla.


## Mərhələ 7 yenilənməsi: razılıq və namizəd portalı

Yenilənmiş kod `db.init()` zamanı yeni portal cədvəllərini və `crossborder_consent_at` sütununu avtomatik yaradır. Deploy-dan əvvəl SQLite/PostgreSQL bazasının və `/data/uploads` qovluğunun backup-ını alın.

Xarici AI xidmətlərinə ötürmə razılığı yoxdursa yeni CV-lər `manual_review` statusunda qalır. HR yükləməsi/ZIP importu zamanı checkbox yalnız namizədin ayrıca razılığı artıq alınıb sənədləşdirilibsə seçilməlidir. Email importu avtomatik AI emalına başlamır; HR namizəd kartında razılıq sənədinin istinadını qeyd etməlidir.

`static/privacy.html`-dəki hüquqi placeholder-ları doldurmadan və `LEGAL_COMPLIANCE_AZ.md` yoxlama siyahısını hüquqşünasla tamamlamadan bu mətnin qanuna tam uyğunluq təmin etdiyini iddia etməyin.
