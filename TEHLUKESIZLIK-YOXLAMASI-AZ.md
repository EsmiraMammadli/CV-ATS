# Təhlükəsizlik özünü-yoxlaması (R5)

> **Vacib:** bu yoxlamanı müstəqil şirkət aparmayıb. Bu, **penetrasiya testi və ya kriptoqrafik audit deyil**. Kodu hazırlayan tərəf öz kodunu avtomatlaşdırılmış sınaqlarla yoxlayıb. Real istifadəçi məlumatı varsa və ya müştəri/qanun tələb edirsə, müstəqil pentest sifariş edin.

## 1. Avtomatlaşdırılmış hücum sınağı — `scripts/security_selftest.py`

Skript 127.0.0.1-də müvəqqəti server qaldırır, sintetik məlumatla real HTTP sorğuları və real Chrome ilə işləyir. Production və staging-ə qoşulmur.

| Bölmə | Nə yoxlanılır | R5 nəticəsi |
|---|---|---|
| A. Avtorizasiya | 142 `/api` marşrutunun hamısı avtomatik tapılır:<br>• anonim istifadəçi 105 qorunan marşrutda → 401<br>• viewer 54 dəyişdirici marşrutda → 403<br>• HR 14 admin marşrutunda → 403<br>• HR admin hesabı yarada bilmir | Keçdi |
| B. Public token-lər (IDOR) | Təsadüfi, dəyişdirilmiş və injection token-lər heç nə açmır; public cavabda email, telefon və daxili ID yoxdur | Keçdi |
| C. CSRF | Başqa saytın `Origin` başlığı → 403. Saxta `X-Forwarded-Host` → 403. Cookie: `HttpOnly` və `SameSite=Lax` | Keçdi, **1 boşluq düzəldildi** |
| D. Başlıqlar | CSP, X-Frame-Options, nosniff, Referrer-Policy; namizəd səhifələrində `no-store` | Keçdi |
| E. Brute force | Ardıcıl səhv parollar → 429 | Keçdi |
| F. Fayl yükləmə | Rədd olunanlar:<br>• adı dəyişdirilmiş `.exe`<br>• `.html` və `.svg`<br>• başqa formatda saxta `.docx`<br>• yol keçidi (`../`) olan ad<br>• ZIP içində "zip slip"<br>• **DOCX zip bomb** (300 MB açılan) | Keçdi, **1 boşluq düzəldildi** |
| G. SQL injection | 40 GET marşrutu × 4 payload: 500 xətası yoxdur, heş sızmır, cədvəllər yerindədir | Keçdi |
| H. Saxlanılan XSS | Real Chrome-da yoxlandı: namizəd adı, vakansiya adı və namizədin public qeydindəki skript HR interfeysində icra olunmur | Keçdi |
| I. Yol keçidi | Statik yolla `main.py`, `.env` və baza oxunmur; backup yükləmədə `../` işləmir | Keçdi |

Son nəticə: `SECURITY_SELFTEST=PASSED (37/37)`.

### Tapılıb düzəldilən iki boşluq

1. **DOCX zip bomb (orta–yüksək risk).** DOCX əslində ZIP faylıdır. Public müraciət formundan 1 MB-lıq fayl göndərilə bilərdi ki, açılanda yüzlərlə MB, hətta GB yer tutsun. Bu, serverin yaddaşını doldurub tətbiqi dayandıra bilərdi.
   - **Düzəliş:** `parser._docx_guard`. Açılmış ölçü 60 MB-dan böyükdürsə və ya sıxılma əmsalı şübhəlidirsə, fayl oxunmadan rədd edilir.
   - Limitlər `DOCX_MAX_EXPANDED_MB` və `DOCX_MAX_RATIO` ilə dəyişdirilir.
   - **Test:** `tests/test_hardening.py::test_docx_zip_bomb_is_rejected_before_parsing`.
2. **CSRF yoxlamasında `X-Forwarded-Host` (aşağı risk).** Tətbiq bu başlığı həmişə "öz saytı" sayırdı.
   - Brauzer başqa saytdan bu başlığı CORS icazəsi olmadan göndərə bilmir, ona görə real istismar çətin idi.
   - **Düzəliş:** başlıq artıq yalnız `TRUST_PROXY=1` olanda nəzərə alınır. Production-da Caddy bu başlığı özü yazır.
   - **Test:** `tests/test_hardening.py::test_forged_forwarded_host_does_not_bypass_csrf`.

## 2. Backup şifrələməsinin kod baxışı (`backup_crypto.py`)

| Mövzu | Baxış nəticəsi |
|---|---|
| Alqoritm | AES-256-GCM (autentifikasiyalı). Açar hər fayl üçün HKDF-SHA256 ilə 32 baytlıq təsadüfi salt-dan törədilir |
| Nonce | Record sayğacıdır. Hər faylın açarı unikal olduğundan nonce eyni açarla təkrarlanmır |
| AAD | Başlıq (magic + salt), record nömrəsi və uzunluq. Record-ların yeri dəyişəndə, kəsiləndə, başqa fayldan köçürüləndə və ya salt dəyişəndə şifrə açılmır |
| Faylın sonu | Sıfır uzunluqlu autentifikasiyalı son record. Sondan kəsilmə və əlavə məlumat aşkarlanır |
| Uğursuz açılış | Nəticə yalnız tam yoxlamadan sonra dərc olunur (atomik link). Xəta olanda müvəqqəti fayl silinir |
| Köhnə Fernet arxivləri | Oxunur (autentifikasiyalı). Yaddaşı qorumaq üçün 128 MB limiti var |
| Qalan risk | Açarın rotasiyası yoxdur. Açar itərsə, bütün backup-lar açılmaz olur, ona görə açarı parol menecerində saxlayın. Açar sızarsa, bütün backup-lar açıla bilər |

Testlər (`tests/test_streaming_crypto.py`, 20 test) bu halları yoxlayır:
- başlıq, şifrəli mətn, kəsilmə, əlavə, son record-un itməsi, böyük record, yerdəyişmə;
- **R5-də əlavə edilənlər:** başqa arxivdən record köçürmək, ortadan record silmək, başqa faylın salt-ı ilə başlıq.

## 3. Asılılıqlar və statik analiz

- **`pip-audit -r requirements.txt`:** məlum zəiflik yoxdur (skan tarixi: 2026-12-14).
- **`bandit`:**
  - 0 yüksək nəticə var;
  - 15 orta nəticə var, hamısı B608 ("SQL sətri formatlanır");
  - hər biri əl ilə yoxlandı: cədvəl və sütun adları sabit siyahılardan gəlir, istifadəçi dəyərləri həmişə `?` parametri ilə ötürülür. Hamısı yalan pozitivdir.
- **Docker image skanı:** bu iş mühitindən Docker Hub və Trivy yükləməsi əlçatan deyil. Ona görə skan serverdə aparılır:
  1. `bash scripts/prod/rehearse.sh` işlədin;
  2. sonra `bash scripts/prod/image_scan.sh` işlədin;
  3. nəticə `IMAGE_SCAN=CLEAN` və ya `IMAGE_SCAN=FINDINGS n` olur.

## 4. Necə təkrarlamaq

```bash
cd cv-ats-final
python scripts/security_selftest.py "$PWD" /usr/bin/google-chrome
python -m pytest -q tests/test_hardening.py tests/test_streaming_crypto.py
pip-audit -r requirements.txt
```
