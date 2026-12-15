# CV ATS — işə qəbul üçün namizəd izləmə sistemi

HR komandası üçün açıq mənbəli **Applicant Tracking System**. CV-ləri qəbul edir, vakansiya meyarlarına görə təhlil edir, müsahibələri təqvimlə planlaşdırır və namizədi müraciətdən işə qəbula qədər izləyir. İnterfeys Azərbaycan dilindədir, namizəd məktubları AZ/EN dillərindədir.

> Sistem yekun qərarı **vermir**: AI yalnız köməkçidir, mərhələ və qərar həmişə HR-dadır.

## Əsas imkanlar

**CV və namizədlər**
- PDF/DOCX CV yükləmə (tək, toplu, ZIP, email qutusundan), ictimai karyera səhifəsi və müraciət forması
- Gemini ilə CV təhlili və meyarlar üzrə bal (yalnız namizədin xarici AI razılığı ilə), skan CV üçün Azure OCR
- Təkrar müraciətlərin aşkarlanması, talent pool, hesabatlar
- **Səbət**: silinən namizəd 30 gün saxlanılır, seçilmiş/hamısı bərpa və ya həmişəlik silinə bilər

**Müsahibə və təqvim**
- Google Calendar və Outlook inteqrasiyası, iş saatı və nahar fasiləsi nəzərə alınmaqla avtomatik boş vaxt
- Namizəd linkdən "Uyğundur" deyir və ya bir dəfə boş vaxtlarını yazır — sistem qeydi oxuyub ilk uyğun vaxtı təsdiqləyir
- **Panel müsahibə** (bir neçə müsahibəçi), HR-lar arasında bölgü (növbə ilə, ən az yüklü, ən tez boş)
- **Bir ümumi şirkət təqvimi** rejimi: paralel müsahibələr, müsahibəçilər hadisəyə dəvət olunur
- Təqvimdən əl ilə silinən müsahibənin avtomatik "Ləğv edilib" statusu
- Scorecard, suallar üzrə qiymət və şərh, birləşmiş yekun bal; təklif (offer) və işə qəbul təsdiqi

**Namizəd tərəfi**
- Şəxsi portal: status, sənəd yükləmə, sual vermə; "Mənim məlumatlarım" səhifəsində baxış və silinmə sorğusu
- Bütün məktublarda portal linki, Bakı vaxtı ilə vaxtlar

**Təhlükəsizlik və etibarlılıq**
- Rollar (admin, HR, viewer), sessiya nəzarəti, giriş limitləri, CSRF və CSP qorunması, audit jurnalı
- AES-256-GCM ilə şifrəli gündəlik backup, xəta halında təkrar cəhd edən dayanıqlı növbə
- Release skriptləri: canlı bazanın surətində məşq → deploy → avtomatik geri qaytarma

## Texnologiyalar

Python 3.12 · FastAPI · SQLite (WAL) və ya PostgreSQL · vanilla HTML/JS · Docker + Caddy (avtomatik HTTPS) · istəyə görə Redis/RQ

## Lokal işə salmaq

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\Activate.ps1     Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # ADMIN_PASSWORD yazın; lokal üçün COOKIE_SECURE=0
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Brauzerdə `http://127.0.0.1:8000` — istifadəçi `admin`, parol `.env`-dəki `ADMIN_PASSWORD`.
Açarlar (Gemini, SMTP, Google/Microsoft) yazılmasa, həmin funksiyalar sadəcə söndürülü qalır.

## Serverdə (Docker + HTTPS)

```bash
cp .env.production.example .env   # domen, parollar, açarlar
python scripts/check_config.py .env
docker compose up -d --build
```

Mövcud quraşdırmanı yeniləmək üçün: `scripts/prod/preflight.sh` → `rehearse.sh` → `deploy.sh` (problem olsa `rollback.sh`). Ətraflı: [DEPLOY.md](DEPLOY.md), [ROLLBACK-AZ.md](ROLLBACK-AZ.md).

## Testlər

```bash
pytest -q                     # 357 test
bash scripts/verify_local.sh  # sintaksis + JS + shell + bütün testlər
```

Brauzer reqressiyaları (`scripts/browser_*.py`) və daxili təhlükəsizlik sınağı (`scripts/security_selftest.py`) Playwright + Chrome ilə işləyir.

## Sənədlər

| Fayl | Mövzu |
|---|---|
| [TEXNIKI-README.md](TEXNIKI-README.md) | Bütün funksiyaların ətraflı texniki təsviri |
| [HR-BOLGU-AZ.md](HR-BOLGU-AZ.md) | HR bölgüsü, ümumi təqvim, panel müsahibə |
| [TEHLUKESIZLIK-YOXLAMASI-AZ.md](TEHLUKESIZLIK-YOXLAMASI-AZ.md) | Təhlükəsizlik özünü-yoxlaması |
| [HUQUQI-YOXLAMA-AZ.md](HUQUQI-YOXLAMA-AZ.md) · [LEGAL_COMPLIANCE_AZ.md](LEGAL_COMPLIANCE_AZ.md) | Şəxsi məlumatlar üzrə yoxlama siyahısı |
| [AI_DECISION_POLICY.md](AI_DECISION_POLICY.md) | AI-nin qərar prosesindəki rolu |

## Məxfilik qeydi

Repoda heç bir real açar, parol və ya namizəd məlumatı yoxdur. `.env`, baza faylları və yüklənən CV-lər `.gitignore` ilə xaric edilib. `.env*.example` fayllarında yalnız nümunə dəyərlər var. Hüquqi sənədlər məlumat xarakterlidir və hüquqi məsləhət deyil.
