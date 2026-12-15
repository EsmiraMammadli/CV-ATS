# CV ATS

HR üçün CV analiz və namizəd izləmə sistemi. FastAPI + SQLite + sadə HTML/JS.

## İşə salmaq

```bash
pip install -r requirements.txt
cp .env.example .env        # açarları və ADMIN_PASSWORD-u doldur
uvicorn main:app --reload
```

Brauzerdə: http://localhost:8000

Köhnə `ats.db` faylını bu qovluğa qoyarsan, sistem onu ilk açılışda özü yeniləyir (məlumat itmir).
Köhnə namizədlərin orijinal faylı saxlanmadığı üçün onlarda "CV-ni aç" olmayacaq; yeni yüklənənlərdə olacaq.

## Docker

```bash
docker build -t cv-ats .
docker run -p 8000:8000 --env-file .env -v ats-data:/data cv-ats
```

## Testlər

```bash
pytest -q
```

## Nə var

- Namizədin adı, email və telefonu CV-dən çıxarılır; cədvəldə ad göstərilir, fayl ən sonda
- Qiymətləndirmə modeli ad/email/telefon görmür (blind screening); "Adları gizlət" düyməsi HR ekranında da adları gizlədir
- Orijinal CV saxlanır və panelin içində açılır
- İş elanından kriteriya layihəsi (Gemini), HR düzəldib təsdiq edir
- Arxa planda emal + irəliləyiş çubuğu; server yenidən başlayanda yarımçıq işlər davam edir
- Kanban lövhəsi, qeydlər, tarixçə (audit log), mərhələ dəyişəndə səbəb
- Qərarlar: Uyğundur / Yoxlanmalıdır / Aşağı uyğunluq. Sistem heç vaxt avtomatik "Rədd edilib" etmir
- Prompt injection aşkarlama, fayl ölçüsü/tipi yoxlaması. Eyni vakansiyada eyni fayl yenidən yüklənmir; eyni şəxsin başqa vakansiyaya və ya fərqli faylla müraciəti aşkarlanır (aşağıda "Təkrar müraciət")
- Vakansiyanı sonradan redaktə etmək, versiya tarixçəsi və istənilən köhnə versiyaya qayıtmaq, vakansiyanı silmək
- Kriteriya dəyişəndə namizədləri yenidən qiymətləndirmək (CV-lər təkrar oxunmur)
- Filtr, axtarış, müsahibə sualları, email şablonları
- **Yan-yana müqayisə:** siyahıda 2-4 namizədi seçib "Müqayisə et". Ümumi bal, tələblər, meyar balları, müsahibə scorecard-ı, bacarıqların fərqi (ortaq və yalnız birində olanlar), təhsil, dillər; sətir üzrə ən yaxşı xana yaşıl, "Yalnız fərqləri göstər" və "Çap et" var. Namizədlər eyni vakansiyadan olmalıdır. Scorecard görünməsi namizəd kartındakı qaydaya tabedir (hiring manager başqalarının qiymətini öz qiymətini verəndən sonra görür)
- Panel: mərhələlər, bal paylanması, ən çox bacarıqlar
- Excel və CSV export
- Ayrı hesablar və rollar: admin / HR / yalnız baxış (hiring manager). Parollar scrypt ilə hash-lənir, hər addım tarixçədə istifadəçi adı ilə qalır
- Giriş cəhdlərinə rate limit; SECRET_KEY boşdursa avtomatik yaradılır
- Saxlama müddəti (RETENTION_DAYS, standart 180 gün): CV faylı və namizəd məlumatı müddət bitəndə özü silinir
- Public müraciət səhifəsi: vakansiya üçün link, namizəd CV-ni razılıq qeyd xanası ilə özü yükləyir (kriteriyalar görünmür)
- CV faylının məzmunu uzantıya uyğun gəlmirsə, qəbul edilmir; şübhəli mətn olan CV avtomatik "Uyğundur" olmur

## Hesabatlar

"Hesabatlar" bölməsi (bütün rollar görür, ad və əlaqə məlumatı yoxdur; "Bu vakansiya" / "Bütün vakansiyalar" və dövr seçimi, CSV yükləmə):

- **Mərhələlər üzrə konversiya:** Yeni → Shortlist → Müsahibə → Təklif. Hər mərhələyə çatanların sayı, əvvəlkindən və ümumi müraciətdən faizi, hazırda orada olanlar və orada rədd edilənlər. Mərhələni atlayan namizəd sonrakı mərhələyə görə sayılır.
- **İşə qəbul müddəti:** müraciətdən hər mərhələyə ilk çatana qədər orta və median gün; mərhələdə orta qalma (darboğazı görmək üçün); vakansiya açılandan ilk təklifə qədər gün.
- **Mənbə effektivliyi:** mənbə (HR yükləməsi/ZIP, public forma, email qutusu) üzrə namizəd sayı, orta bal, "Uyğundur", müsahibəyə və təklifə çatma, rədd faizi. 5-dən az namizədi olan mənbə "az nümunə" kimi işarələnir.

Müddətlər yeni cədvəldən yox, namizədin tarixçəsindəki mərhələ dəyişikliklərindən hesablanır, ona görə köhnə bazadakı məlumat üçün də işləyir. Mərhələni heç dəyişməyən namizədin vaxtı yoxdur, o yalnız saylarda görünür. "Təklif" mərhələsi son müsbət mərhələ sayılır (sistemdə ayrıca "İşə götürülüb" mərhələsi yoxdur).

## Təkrar müraciət

Eyni şəxs bir neçə vakansiyaya (və ya eyni vakansiyaya fərqli faylla) müraciət edəndə HR bunu görür:

- **Eyni şəxs:** eyni email (Gmail-də nöqtə və `+etiket` nəzərə alınmır), eyni telefon (`+994 50 123 45 67`, `050 123 45 67`, `501234567` eyni sayılır) və ya eyni CV faylı.
- **Ehtimal:** yalnız ad uyğundur (sözlərin sırası və "oğlu/qızı" nəzərə alınmır), email və telefon uyğun gəlmir. Eyni adlı iki fərqli adam ola bilər, ona görə bu səviyyə yalnız kiçik xəbərdarlıq kimi göstərilir və tarixçəyə yazılmır.
- Siyahıda sarı nişan, namizəd kartında digər müraciətlərin siyahısı (vakansiya, mərhələ, bal, səbəb); "eyni şəxs" tapılanda emaldan sonra tarixçəyə qeyd düşür.
- Sistem heç nəyi avtomatik birləşdirmir, silmir və ya rədd etmir.
- Məlumat yalnız admin və HR-a görünür (namizəd başqa vakansiyada rədd edilibsə, hiring manager bunu görməməlidir). Public müraciət formu heç vaxt təkrarı bildirmir.
- Köhnə bazadakı namizədlər üçün açarlar ilk açılışda özü doldurulur.

## Qeydiyyat və hesab təhlükəsizliyi

- Admin "İstifadəçilər"dən email, istifadəçi adı və müvəqqəti parol ilə dəvət edir.
- **Açıq qeydiyyat (admin təsdiqi ilə):** `OPEN_REGISTRATION=1` və SMTP qurulubsa, giriş pəncərəsində "Qeydiyyat sorğusu" linki görünür (`/register.html`). Sorğu verən ad, istifadəçi adı, email, **öz parolu** və adminin verdiyi **qeydiyyat kodunu** (`REGISTRATION_CODE`, 8+ simvol; kodsuz qeydiyyat açılmır) yazır, emailə gələn linkdə emailini təsdiqləyir. Bundan sonra admin "İstifadəçilər"də sorğunu görür (adminlərə email gedir), **rolu özü seçib** təsdiqləyir və ya rədd edir. Təsdiqə qədər giriş yoxdur: düzgün parolla belə "admin təsdiqini gözləyir" cavabı gəlir. Emailini təsdiqləməyən sorğu təsdiqlənə bilmir və 7 gündən sonra silinir. Email ünvanının qeydiyyatda olub-olmadığı kənara bilinmir; qeydiyyat IP və email üzrə rate limitlidir. Standart olaraq söndürülüdür.
- Hesab email təsdiqlənənə qədər işləmir. İstifadəçi linkə daxil olub öz parolunu təyin edir, müvəqqəti parol ləğv olunur.
- Giriş: istifadəçi adı **və ya** email + parol.
- Parol, istifadəçi adı və email dəyişikliyi emailə gələn təsdiq linki basılmayınca qüvvəyə minmir (email dəyişəndə link yeni ünvana gedir, köhnəyə xəbərdarlıq gedir).
- Bunların işləməsi üçün `.env`-də `SMTP_*`, `MAIL_FROM` və `PUBLIC_BASE_URL` mütləq doldurulmalıdır.
- SMTP yoxdursa admin dəvət linkini ekranda görür və əllə göndərə bilir.

## Təklif məktubu və referans yoxlaması

- Namizəd kartında **Email** tabından **Təklif** seçərək təklif məktubunun qaralamasını yaradın. Mövzu və məktub mətni redaktə oluna, yadda saxlanıla və SMTP qurulubsa HR-ın ayrıca təsdiqindən sonra göndərilə bilər. Qaralama yaradılması məktubu göndərmir.
- **Referanslar** tabında namizədin razılığı ilə referans şəxsin adı, şirkəti, vəzifəsi və əlaqə məlumatları qeyd olunur. HR yoxlama statusunu (gözləyir, əlaqə saxlanılıb, təsdiqlənib, əlçatan deyil, narahatlıq var) və yoxlama qeydlərini dəyişə bilər. Sistem referans şəxslə özü əlaqə saxlamır; nəticə HR tərəfindən əl ilə təsdiqlənir və namizəd tarixçəsinə yazılır.

## Toplu namizəd köçürməsi

Namizəd siyahısında sətirlərin checkbox-ları ilə bir neçə namizədi, yaxud başlıq checkbox-u ilə filtrə uyğun görünən namizədlərin hamısını seçin. **Seçilənləri köçür** düyməsi hədəf vakansiyanı seçməyə imkan verir. Mövcud `/api/candidates/move` API-si istifadə olunur; təkrar CV-lər və artıq hədəf vakansiyada olan namizədlər səbəbi ilə birlikdə nəticədə göstərilir. Köçürmə zamanı müsahibə sualları sıfırlanır, gözləyən təsdiqlər və açıq müsahibə linkləri ləğv olunur; istəyə görə yeni vakansiyanın meyarları ilə yenidən qiymətləndirmə növbəyə qoyulur. Bir sorğuda maksimum 200 namizəd işlənir.

## Google / Microsoft SSO

`.env`-də `PUBLIC_BASE_URL` və uyğun `GOOGLE_SSO_CLIENT_ID`, `GOOGLE_SSO_CLIENT_SECRET`, `MICROSOFT_SSO_CLIENT_ID`, `MICROSOFT_SSO_CLIENT_SECRET` dəyərlərini qurun. Microsoft üçün lazım olsa `MICROSOFT_SSO_TENANT` seçin (standart `common`). OAuth tətbiqlərində callback ünvanları müvafiq olaraq `<PUBLIC_BASE_URL>/api/sso/google/callback` və `<PUBLIC_BASE_URL>/api/sso/microsoft/callback` olmalıdır. Giriş pəncərəsində yalnız konfiqurasiya edilmiş provayderlərin düymələri görünür. SSO mövcud ATS hesabını provayderin təsdiqlənmiş email ünvanı ilə uyğunlaşdırır; avtomatik hesab yaratmır. Hesab aktiv, email təsdiqlənmiş və admin tərəfindən təsdiqlənmiş olmalıdır. OAuth state imzalanır, brauzerə bağlı qısaömürlü HttpOnly cookie ilə yoxlanır və təkrar istifadəyə qarşı qorunur.

## Sessiyalar, kilid və jurnal

- Hər giriş serverdə sessiya kimi saxlanır. "Hesabım"da aktiv sessiyalar görünür; tək-tək, "digərlərindən çıx" və "hamısından çıx" ilə bağlanır. Admin istənilən istifadəçinin sessiyalarını bağlaya bilər. Parol dəyişəndə/sıfırlananda hamısı bağlanır.
- 5 ardıcıl uğursuz parol cəhdindən sonra hesab 15 dəqiqə kilidlənir (düzgün parol da keçmir), emaili olan adminlərə xəbərdarlıq gedir. Admin kilidi "İstifadəçilər"dən açır.
- Tanınmayan cihazdan (brauzer cookie-si ilə tanınır) girişdə istifadəçiyə email gedir. İlk giriş bildiriş yaratmır.
- "Fəaliyyət jurnalı" (yalnız admin): giriş/çıxış, uğursuz cəhdlər, kilid, sessiya bağlanması, hesab və parol/email/ad dəyişiklikləri. 365 gündən köhnə qeydlər silinir.

## İşə qəbul axını

- **Müsahibə vaxtı:** namizəd kartı, Müsahibə tabı. HR yalnız bir konkret vaxt, ünvan/görüş linki və müddət seçir; dəvət məktubu qaralama kimi yaranır və HR Email tabında təsdiqləyib göndərir. Namizəd `/schedule.html` səhifəsində "Uyğundur / Suitable" və ya "Uyğun deyil / Not suitable" düyməsini seçir. Uyğun deyil cavabında HR-a email bildirişi gedir; HR yeni vaxt yarada bilər. Eyni müsahibəçi üçün eyni vaxt iki namizədə verilmir. **Təqvim sinxronizasiyası (Google/Outlook, OAuth):** müsahibəçi "Hesabım > Təqvim"dən öz təqvimini bir dəfə qoşur. Namizəd vaxtı təsdiqləyəndə hadisə vaxt linkini yaradan istifadəçinin təqvimində yaranır, vaxt ləğv ediləndə silinir (namizəd tarixçəsində iz qalır). Yalnız hadisə yaratmaq/silmək icazəsi istənir, təqvim oxunmur; yenilənmə tokeni bazada şifrələnmiş saxlanır. Namizədə Google Calendar dəvəti `CALENDAR_INVITE_CANDIDATE=1` ilə göndərilir. Namizədin `.ics` və Google/Outlook keçidləri qalır. Qurmaq üçün `.env.example`-dəki `GOOGLE_*` / `MS_*` açarları və `PUBLIC_BASE_URL` lazımdır. Müsahibəçinin təqvimində başqa görüşlə toqquşma yoxlanmır.
- **Müsahibə nəticəsi və təklif:** namizəd `Offer` mərhələsinə keçiriləndə HR təklif tarixini, ünvanı və cavab deadline-ını daxil edir; namizədə AZ/EN məktubu avtomatik göndərilir. Məktubda `/offer.html` səhifəsinə fərdi link var. Namizəd təklifi qəbul və ya rədd edə bilər. Cavab müddəti bitdikdə link deaktiv olur. Namizədin cavabı tarixçədə qeydə alınır və HR-a email bildirişi göndərilir. `Rejected` mərhələsində avtomatik təəssüf məktubu göndərilir. Bu iki nəticə məktubu HR qaralaması deyil, SMTP vasitəsilə avtomatik göndərişdir.
- **Scorecard:** hər meyar üzrə 1-5 bal və tövsiyə. HR, admin və hiring manager verə bilər. Başqalarının qiymətini hiring manager öz qiymətini verəndən sonra görür.
- **Status izləmə:** namizədin gizli linki (`/status.html`) yalnız mərhələni göstərir, bal və qeydləri yox. Aralıq mərhələlərdə status məktubunun qaralaması yarana bilər (`AUTO_STATUS_DRAFTS=0` ilə söndürülür); `Offer` və `Rejected` nəticə məktubları isə yuxarıdakı qaydada avtomatik göndərilir.
- **Təsdiq sorğusu:** Təsdiq tabından hiring manager-ə sorğu gedir (email + "Təsdiqlərim"). Viewer rolu qərar verə bilir, amma namizəd mərhələsini dəyişə bilmir.
- **Şablonlar və köçürmə:** "Şablon kimi saxla" / "Vakansiya şablonları"; namizəd kartında "Köçür" (yeni meyarlarla yenidən qiymətləndirmə).
- **CV idxalı:** "ZIP ilə idxal". LinkedIn və iş saytlarından birbaşa idxal yoxdur: onların şərtləri avtomatik yığmağa icazə vermir. CV-ləri yükləyib ZIP edin.
- **Email qutusundan idxal (IMAP):** `IMAP_*` doldurulsa, "Email-dən çək" düyməsi (və ya `IMAP_POLL_MINUTES` ilə avtomatik) qutudakı yeni məktubların əlavələrini (pdf, docx, şəkil) CV kimi idxal edir. LinkedIn və iş saytlarından gələn müraciət bildirişləri qutuya düşürsə və CV əlavə olunubsa, onlar da bu yolla işlənir; saytların özünə qoşulmuruq. Məktubun mətni oxunmur (yalnız əlavələr), imza loqoları kimi inline/kiçik şəkillər keçilir. Vakansiya məktubun mövzusundakı vakansiya adından təyin olunur (ən uzun uyğun ad), tapılmasa `IMAP_DEFAULT_VACANCY_ID`, o da yoxdursa məktuba toxunulmur və jurnalda "uyğun vakansiya yoxdur" qalır. Eyni məktub (Message-ID) iki dəfə idxal olunmur, məktub silinmir, yalnız "oxunub" işarələnir (`IMAP_MARK_SEEN=0` ilə söndürülür). Namizədin razılığı public formdakı kimi qeyd olunmur və avtomatik "müraciətiniz alındı" məktubu getmir.

## Şəffaflıq və keyfiyyət

- **CV sitatları:** hər mütləq tələb və meyar üçün balı əsaslandıran CV parçası göstərilir. Sitatı bal verən model yox, ayrıca addım tapır; kod onun CV mətnində **sözbəsöz** olduğunu yoxlayır, uydurma və əlaqə məlumatı olan sitatlar atılır. Sitat balı dəyişmir. Köhnə namizədlər üçün "CV sitatlarını tap" düyməsi var. `QUOTES_ENABLED=0` ilə söndürülür.
- **Ədalətlilik hesabatı:** bal paylanması, təcrübə/mənbə/fayl formatı qrupları üzrə shortlist nisbəti (dörddə dörd qaydası), orta bal fərqi, HR qərarlarının sistemdən fərqi, kor qiymətləndirmə bütövlüyü və AI sabitlik testi. Sistem cins/yaş/milliyət kimi qorunan məlumatı toplamır, ona görə yalnız qanuni proksilərə baxılır. Nəticə siqnaldır, hökm deyil; qrupda 10-dan az namizəd varsa göstərilmir.
- **HR rəyi və meyar təklifləri:** namizəd kartında "HR rəyi" (hər meyar düzgündür/çox yüksək/çox aşağı, ümumi qərar, çatışmayan meyar). Sistem bunları, HR-ın sistemlə fərqli qərarlarını və müsahibə scorecard-larını birləşdirib qaydalarla təklif çıxarır. Yalnız keçid balı bir kliklə (±10) dəyişir, qalanı əllə redaktə tələb edir. Namizəd silinəndə onun rəyləri də silinir.

## Deploy, ehtiyat nüsxə, monitorinq

- **Domen + HTTPS:** DNS-də domeni serverə yönəldin, 80/443 portlarını açın, `.env`-də `DOMAIN`, `ADMIN_PASSWORD`, `PUBLIC_BASE_URL=https://<DOMAIN>` yazın, `./deploy.sh` işlədin. `docker-compose.yml` tətbiqi və Caddy-ni (Let's Encrypt sertifikatını özü alır və yeniləyir) qaldırır; `COOKIE_SECURE` və `TRUST_PROXY` orada avtomatik təyin olunur. Yeniləmək üçün `./deploy.sh`-i təkrar işlədin: məlumat volume-larda qalır.
- **Ehtiyat nüsxə:** hər 24 saatdan bir baza + CV faylları `BACKUP_DIR`-ə (Compose-da ayrıca `ats-backups` volume) yazılır, `BACKUP_KEEP_DAYS` (7) gündən köhnələr silinir. Admin üçün interfeys yoxdur, yalnız API var (`/api/backup/status`, `/api/backup/run`, `/api/backup/download/<ad>`). `SECRET_KEY` nüsxəyə daxil deyil: onu ayrıca saxlayın. **Nüsxələr yalnız eyni serverdədir**: server itsə, onlar da itir. Onları başqa yerə köçürün (rclone/rsync ilə `BACKUP_DIR`). Bərpa: serveri dayandırın, `python backup.py restore <fayl>` (mövcud məlumat `.before-restore-*` adı ilə kənara çəkilir). Bərpanı real məlumatdan əvvəl bir dəfə sınayın.
- **Sağlamlıq yoxlaması:** `GET /healthz` giriş tələb etmir, məxfi məlumat vermir (baza, yükləmə qovluğu, son nüsxə), problem olanda 503 qaytarır. UptimeRobot kimi xidmətə və Docker healthcheck-ə qoşulub.
- **Xəta izləmə:** `SENTRY_DSN` yazılsa, işlənməmiş xətalar Sentry-yə gedir; sorğu məzmunu, cookie və istifadəçi məlumatı göndərilmir.

## Deploy statusu

- **Vəziyyət:** sistem serverə deploy edilib (Docker Compose + Caddy, HTTPS).
- **Domen:** `<DOMEN>` (`.env`-də `DOMAIN` və `PUBLIC_BASE_URL=https://<DOMEN>`).
- **Server IP:** `<SERVER_IP>` (domenin A qeydi bu IP-yə yönəlib).
- **Email:** Brevo SMTP qoşulub (`smtp-relay.brevo.com:587`, starttls). Göndərən ünvan Brevo "Senders"-də təsdiqlənib və `MAIL_FROM` ilə eynidir.
- Gizli açarlar (`.env`, `SECRET_KEY`, SMTP açarı) bu sənədə yazılmır.

## Yol xəritəsi (növbəti addımlar)

- **Baza (PostgreSQL):** SQLite 5-10 nəfərlik komanda üçün kifayətdir. Çox istifadəçi və yüzlərlə CV olanda PostgreSQL lazım olacaq.
- **Növbə:** emal indi `ThreadPoolExecutor`-dadır. Redis/RQ və ya Celery ilə növbə server yenidən başlayanda iş itkisini azaldar.
- **Semantik axtarış:** embedding ilə "oxşar namizədlər" və talent pool-da axtarış.
- **Kod strukturu:** `main.py` təxminən 2200 sətirdir, router-lərə bölünməlidir. Əlavə olaraq strukturlu log və AI xərc sayğacı.
- **Karyera səhifəsi:** vakansiyaların ictimai siyahısı və vakansiya yayımı.
- **Namizəd portalı:** status baxışı var; sənəd əlavə etmə və sual-cavab əlavə oluna bilər.
- **Hüquqi:** Azərbaycanda şəxsi məlumat qanununa uyğunluq və AI qərarlarının izahı. Sistem artıq namizədi avtomatik rədd etmir və HR rəyi var; bu istiqamət düzgündür.

## Hələ yoxdur

- **PostgreSQL:** hazırda SQLite (tək server üçün kifayətdir). Keçid üçün bütün SQL sorğuları (SQLite-a məxsus `datetime('now')`, `ON CONFLICT`, `PRAGMA` və s.) və miqrasiya yenidən yazılmalıdır; bu ayrıca iş kimi planlanmalıdır.
- **İnterfeysin ingilis dili:** məktub şablonları iki dillidir, interfeys yalnız Azərbaycancadır.

## Real istifadədən əvvəl

1. `.env`-də `ADMIN_PASSWORD` (uzun, unikal) və `COOKIE_SECURE=1` yaz (HTTPS ilə).
2. `/data` qovluğunu (baza, yüklənmiş CV-lər, `.secret_key`) mütləq saxla və ehtiyat nüsxəsini götür.
3. `static/privacy.html`-dəki şablonu şirkətin adı, email ünvanı və saxlama müddəti ilə yenilə.
4. Public linki yalnız lazım olan vakansiya üçün aktiv et; iş bitəndə söndür.

## Məhdudiyyətlər və əməliyyat qeydləri (vacib)

Bu bölmə sistemin nəyi yoxladığını və nəyin insan/administrator konfiqurasiyası tələb etdiyini açıq göstərir.

### Rate limit və hesab kilidi

- Sorğu rate limit-i artıq SQLite bazasında zaman nişanları ilə saxlanılır. Eyni `DB_PATH`-ı paylaşan worker/proseslər ortaq sayğacdan istifadə edir və server restartından sonra sayğac dərhal sıfırlanmır.
- Rate-limit açarları (IP, email və s.) cədvəldə açıq deyil, SHA-256 heşi kimi saxlanılır. Köhnə qeydlər sorğu zamanı təmizlənir.
- Bu, eyni SQLite faylını paylaşan proseslər üçündür. Ayrı-ayrı serverlər/hostlar öz lokal bazalarından istifadə edirsə, ortaq limit üçün PostgreSQL/Redis kimi paylaşılan store lazımdır. SQLite çox yüksək paralellikli, çox-serverli deployment üçün nəzərdə tutulmayıb.
- Hesab kilidi ayrıca `users` cədvəlində saxlanır: 5 ardıcıl uğursuz parol cəhdi 15 dəqiqəlik kilid yaradır. Bu mexanizm rate limit-dən ayrıdır.

### Cihaz tanıma və yeni giriş məktubları

- Cihaz tanıma uzunömürlü, HttpOnly `ats_device` cookie-si ilə aparılır; əlavə olaraq son 30 gündə eyni IP-dən giriş olub-olmaması yoxlanır.
- Cookie silinərsə, gizli rejimdən istifadə edilərsə və ya yeni IP/şəbəkəyə keçilərsə, sistem əvvəlki cihazı tanımaya və yeni cihaz məktubu göndərə bilər. Bu, təhlükəsizlik bildirişidir, hesabın ələ keçirildiyinin sübutu deyil.
- Eyni IP bir neçə fərqli istifadəçi və ya ortaq şəbəkə tərəfindən istifadə oluna bilər. `TRUST_PROXY=1` yalnız etibarlı reverse proxy arxasında qurulmalıdır; birbaşa internetdən gələn `X-Forwarded-For` başlığına etibar etmək olmaz.

### Email çatdırılması və DNS

- SMTP qurulmayıbsa və ya provayder məktubu qəbul etmirsə, parol/ad/email dəyişikliklərinin təsdiqi, qeydiyyat/təsdiq məktubları, hesab kilidi və yeni cihaz xəbərdarlıqları kimi emailə bağlı axınlar tam işləməyəcək. Bəzi axınlarda admin üçün əl ilə ötürülə bilən link göstərilir; bu, avtomatik email çatdırılmasını əvəz etmir.
- `.env`-də `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM` və `PUBLIC_BASE_URL` dəyərlərini real provayderə uyğun doldurun. `PUBLIC_BASE_URL` HTTPS ünvanı olmalıdır.
- Göndərən domenin DNS-ində provayderin verdiyi SPF və DKIM qeydlərini dərc edin; DMARC siyasəti də qurun. SPF/DKIM/DMARC olmaması və ya uyğunsuzluğu məktubların spam-a düşməsinə, rədd edilməsinə və ya saxtalaşdırma xəbərdarlıqlarına səbəb ola bilər. DNS dəyərləri email provayderindən alınmalıdır; nümunə dəyərləri kor-koranə köçürməyin.
- İstehsal mühitinə keçməzdən əvvəl təsdiq, parol sıfırlama, kilid xəbərdarlığı və təklif məktubu ssenarilərini real inbox-larla yoxlayın.

### Hibrid skorinq (sinonim yoxlaması + model)

- Meyarın adında `skills.py` lüğətindən bacarıq varsa (məs. "Python", "SQL", "Docker"), balın `HYBRID_DET_WEIGHT` (standart 0.3) hissəsi CV-də həmin bacarığın (və sinonimlərinin: JS = JavaScript, Postgres = PostgreSQL, Süni İntellekt = AI) tapılıb-tapılmamasından, qalanı modeldən gəlir. Lüğətdə bacarığı olmayan meyarlarda (məs. "analitik düşüncə") bal yalnız modeldən gəlir.
- Yoxlama bacarığın CV-də **çəkilməsini** ölçür, səviyyəsini yox. Səviyyəni model qiymətləndirir. Bacarıq iş təcrübəsində, layihədə və ya bacarıqlar siyahısında tapıla bilər. Hər meyarın altında "🔎 Sinonim yoxlaması" sətri harada tapıldığını göstərir.
- Mütləq tələbləri kod dəyişmir. Kod və model ziddirsə (məs. model "Python var" deyir, CV-də Python yoxdur), əminlik "aşağı" olur və namizəd avtomatik qərar yox, HR baxışına gedir.
- Lüğət tam deyil: tanınmayan bacarıq "tapılmadı" sayılır və balı aşağı çəkə bilər. Çatışmayan bacarıqları `skills.py`-dəki `_SKILLS` siyahısına əlavə edin. Nəticələr xoşunuza gəlmirsə, `HYBRID_SCORING=0` yalnız-model rejiminə qaytarır; `HYBRID_DET_WEIGHT` payı dəyişir.
- Bu kod yalnız sinonimlərə baxır. İl təcrübəsi, təhsil dərəcəsi kimi şərtləri hələ model qiymətləndirir.

### PDF oxuma

- Mətn qatı olan səhifələr birbaşa oxunur, skan olunmuş səhifələr (qarışıq PDF-lərdə də) tək-tək Azure OCR-a göndərilir. İlk 40 səhifə oxunur (`PDF_MAX_PAGES`), ən çox 20 skan səhifə OCR olunur (`PDF_OCR_MAX_PAGES`). Daha uzun sənədlərdə namizəd kartında xəbərdarlıq görünür.
- Azure Document Intelligence pulsuz (F0) səviyyəsi bir sənədin yalnız ilk 2 səhifəsini oxuyur və aylıq 500 səhifə limiti var. Səhifələr ayrıca göndərildiyi üçün uzun skan PDF-lər oxunur, amma aylıq limit tez bitə bilər.
- Modelə göndərilən CV mətninin həddi `MAX_CV_CHARS` (standart 60000 simvol).

### CV sitatlarının yoxlanması

- Sitat yoxlayıcısı sitatın CV-nin çıxarılmış mətnində sözbəsöz olub-olmadığını yoxlayır; bu, sitatın meyarı həqiqətən sübut etdiyini yoxlamır.
- Sitat mövcud olsa belə, HR onun meyarla əlaqəsini, kontekstini və düzgün şərhini ayrıca yoxlamalıdır. Sitatlar avtomatik balı dəyişmir və təkbaşına işə qəbul qərarı üçün əsas deyil.

### Ədalətlilik hesabatı

- Sistem cins, yaş və milliyyət kimi qorunan xüsusiyyətləri qəsdən toplamır və bu qruplar üzrə birbaşa statistik test aparmır. Hesabat təcrübə ili, müraciət mənbəyi, fayl formatı və CV dolğunluğu kimi proksilərə baxır.
- Proksi göstəricilər qorunan qrupları dəqiq əvəz etmir; nəticə ayrı-seçkiliyin sübutu və ya onun olmadığına zəmanət deyil. İşəgötürən qanuni əsasla ayrıca audit aparmalı və HR qərarlarını nəzərdən keçirməlidir.
- Qrupda standart olaraq 10-dan az namizəd varsa qrup nəticəsi göstərilmir; ümumi nümunə 30-dan azdırsa hesabat ilkin sayılmalıdır. `FAIRNESS_MIN_GROUP` ilə hədd konfiqurasiya edilə bilər, lakin məxfilik və statistik etibarlılıq səbəbindən 10-dan aşağı salınması tövsiyə edilmir.

### Meyar təklifləri və HR rəyi

- Meyar təklifləri hazırda qayda əsaslıdır, ayrıca öyrədilmiş ML modeli deyil. Onlar HR rəyləri, HR-ın sistem qərarından fərqli qərarları və müsahibə scorecard məlumatları yığıldıqca görünür.
- Bir meyar üzrə standart olaraq ən azı 3 HR rəyi tələb olunur (`CRITERIA_MIN_FEEDBACK`). Bəzi təklif növləri üçün əlavə minimum namizəd/scorecard sayı da tətbiq edilir. Yeni və az istifadə olunan vakansiyada təkliflərin boş görünməsi normaldır; bu, sistem xətası demək deyil.
- Təkliflər avtomatik tətbiq edilmir. Keçid balı təklifi məhdud diapazonda tətbiq oluna bilər; digər meyar dəyişiklikləri HR tərəfindən redaktə və təsdiq edilməlidir. HR rəylərinin keyfiyyəti və ardıcıllığı nəticənin keyfiyyətinə birbaşa təsir edir.

### Tövsiyə olunan buraxılış yoxlaması

1. Eyni `DB_PATH`-ı paylaşan iki worker ilə rate limit-in ortaq işlədiyini və restartdan sonra sayğacın qaldığını sınaqdan keçirin.
2. SMTP test məktublarını Gmail/Outlook daxil olmaqla bir neçə provayderdə yoxlayın; SPF, DKIM və DMARC nəticələrini DNS/email provayderinin alətləri ilə təsdiqləyin.
3. Gizli rejim, cookie silinməsi və fərqli IP ssenarilərində cihaz bildirişlərinin gözlənilən davranışını yoxlayın.
4. HR sitatları və ədalətlilik siqnallarını insan tərəfindən yoxlamadan avtomatik qərar kimi istifadə etməyin.

## PostgreSQL-ə keçid (böyük komanda / istehsal mühiti)

Layihə SQLite ilə əvvəlki kimi işləməyə davam edir. PostgreSQL-ə keçid üçün məlumat bazasını ayrıca işə salın və əvvəlcə mövcud SQLite məlumatlarını köçürün. Mənbə `ats.db` və `uploads/` qovluğu köçürmə və yoxlama tamamlanana qədər saxlanmalıdır.

1. `.env` faylında `POSTGRES_DB`, `POSTGRES_USER`, güclü `POSTGRES_PASSWORD` və `DATABASE_URL` təyin edin. Docker daxilində host `postgres` olmalıdır:

   `DATABASE_URL=postgresql://cvats:PAROL@postgres:5432/cvats`

2. PostgreSQL xidmətini başladın:

   `docker compose --profile postgres up -d postgres`

3. Mövcud tətbiq konteynerinin `/data/ats.db` faylını istifadə etdiyinə əmin olun. Köçürmə skriptini tətbiq konteynerində başladın:

   `docker compose run --rm app python migrate_sqlite_to_postgres.py /data/ats.db`

   Skript hədəf cədvəllər boş deyilsə məlumatı yazmadan dayanır. Mənbə SQLite faylı dəyişdirilmir. CV faylları ayrıca `/data/uploads` volume-da qalmalıdır.

4. Köçürmə nəticəsində cədvəl saylarını yoxlayın, sonra `.env`-dəki `DATABASE_URL` aktiv olduğu halda tətbiqi yenidən yaradın:

   `docker compose up -d --build app`

5. `/healthz`, giriş, vakansiya siyahısı, namizəd detalları və CV faylı yükləməsini yoxlayın. SQLite nüsxəsini və əvvəlki deploy backup-larını yoxlamalar bitənə qədər saxlayın.

PostgreSQL rejimində backup `pg_dump` ilə alınır və `pg_restore` ilə bərpa edilir. Docker image-də `postgresql-client` mövcuddur. `SECRET_KEY` sabit və `.env` daxilində olmalıdır; PostgreSQL rejimində boş qala bilməz. Onu ZIP-ə və ya Git-ə əlavə etməyin.

**Qeyd:** PostgreSQL-ə keçid etməzdən əvvəl serverdə ayrıca backup alın. Bu layihə arxivi canlı serverdəki `.env`, domen, IP, Brevo açarları və ya server məlumatlarını dəyişmir.

## Davamlı CV emal növbəsi (Redis + RQ)

ThreadPoolExecutor yerli inkişaf üçün saxlanılıb. İstehsal mühitində CV işlərinin Redis-də qalması və ayrıca worker tərəfindən emal edilməsi üçün:

1. `.env` daxilində `QUEUE_BACKEND=redis` və `REDIS_URL=redis://redis:6379/0` yazın. `RQ_QUEUE_NAME=cvats` standart növbə adıdır.
2. Redis AOF aktiv olan ayrıca volume-da saxlanılır. Tətbiq, Redis və worker-i birlikdə başladın:

   `docker compose --profile queue up -d --build`

   Əgər PostgreSQL profili də aktivdirsə, hər iki profili göstərin: `docker compose --profile postgres --profile queue up -d --build`.

3. Worker vəziyyətini yoxlayın:

   `docker compose logs -f worker`

4. Növbədəki işlər Redis-də saxlanır. Namizədin `queued/processing` statusu isə DB-də qalır; Redis əlçatmaz olanda tətbiq işi itirmir, bərpa dövrü Redis qayıdanda işi yenidən növbəyə verir.

`RQ_JOB_TIMEOUT` bir CV emalının maksimum müddətidir (standart 3600 saniyə). `QUEUE_RECOVERY_SECONDS` DB-də qalmış işlərin yenidən növbəyə qoyulma intervalıdır (standart 30 saniyə). Worker və web konteynerləri eyni `/data` volume-u paylaşmalıdır ki, CV fayllarını eyni yerdən oxusunlar. PostgreSQL aktivdirsə, worker də eyni `DATABASE_URL` istifadə edir.

Thread rejimində (standart) əlavə Redis xidməti tələb olunmur; əvvəlki lokal test və inkişaf axını dəyişmir.


## Semantik axtarış və oxşar namizədlər

Semantik axtarış Gemini embedding modelindən istifadə edir. `GEMINI_API_KEY` mövcud olduqda `SEMANTIC_SEARCH_ENABLED=1` ilə aktivdir. Standart model `gemini-embedding-001`, ölçü 768-dir. `Talent pool` bölməsində təbii dildə axtarış etmək, namizəd kartından isə ona oxşar namizədləri tapmaq mümkündür.

Məxfilik qoruması: vektor yalnız namizəd talent pool üçün ayrıca razılıq verəndə yaradılır. Embedding mətninə ad, email, telefon və ünvan daxil edilmir. Axtarış nəticələri yalnız razılığı qüvvədə olan namizədlərdən qaytarılır. Razılıq geri götürüldükdə embedding silinir; razılıq müddəti bitdikdə axtarışdan çıxarılır və gündəlik təmizləmə zamanı embedding də silinir. Embedding-lər JSON vektor kimi saxlanır; yüzlərlə CV üçün ayrıca vector database tələb etmir.

Embedding yaradılması və axtarış sorğuları Gemini API istifadəsinə daxildir və provayder tariflərinə uyğun xərc yarada bilər. `SEMANTIC_BACKFILL_SECONDS` köhnə razılıqlı namizədləri kiçik partiyalarla indeksləmə intervalıdır (standart 300 saniyə). `SEMANTIC_SEARCH_ENABLED=0` ilə funksiyanı tam söndürmək mümkündür.


## Loglama, AI tokenləri və xərc sayğacı

Tətbiq JSON formatlı logları stdout-a yazır; `LOG_LEVEL` və `LOG_FORMAT` ilə səviyyə/format dəyişir. `LOG_FILE` verilsə, ölçüsü məhdudlaşdırılmış rotating log faylı da yaradılır. HTTP loglarında yalnız metod, route şablonu, status və müddət saxlanır; query string, CV məzmunu, cookie və şəxsi məlumat loglanmır.

Gemini mətn generasiyası/embedding tokenləri və Azure OCR səhifə sayı `ai_usage` cədvəlinə yazılır. Admin panelində **AI istifadəsi və xərclər** bölməsi son 7/30/90/365 gün üzrə tokenləri, sorğu sayını və model/əməliyyat bölgüsünü göstərir. Dollar xərci avtomatik tarif təxmin etmir: `.env`-də `AI_INPUT_COST_PER_MILLION_USD`, `AI_OUTPUT_COST_PER_MILLION_USD`, `AI_EMBEDDING_COST_PER_MILLION_USD` və `AI_AZURE_OCR_COST_PER_1000_PAGES_USD` qiymətlərini istifadə etdiyiniz provayderin cari tariflərinə uyğun doldurun. Tariflər 0 qalarsa tokenlər qeydə alınır, xərc 0 görünür. Prompt və CV mətni bu cədvəldə saxlanmır.

## Backend modullarının ayrılması

`main.py`-dəki vakansiya və namizəd endpoint-ləri `routers/candidates.py`-yə; health/backup/AI usage `routers/ops.py`-yə; semantik axtarış `routers/semantic_search.py`-yə; məxfilik, email, referans yoxlaması və mailbox endpoint-ləri uyğun `routers/` modullarına ayrılıb. Mövcud `hiring.py`, `insights.py`, `dedupe.py`, `reports.py`, `compare.py`, `calsync.py` router-ləri də ayrıca qalır. `main.py` əsas emal və auth xidmətlərini saxlayır; köhnə daxili funksiyalar üçün uyğunluq alias-ları saxlanılıb. Bu mərhələdə `main.py` 2000+ sətirdən təxminən 1670 sətrə endirilib.


## İctimai karyera səhifəsi və vakansiya yayımı

`/careers.html` bütün dərc edilmiş, statusu açıq olan vakansiyaları ictimai siyahıda göstərir. HR hər vakansiyanın redaktə pəncərəsində **Public müraciət linki** bölməsindən yayımı aktiv/söndürə və linki yeniləyə bilər. Siyahıya yalnız `public_open=1` və `status='open'` olan vakansiyalar düşür; kriteriyalar, bal və daxili HR məlumatları public cavaba daxil edilmir. Namizəd kartındakı müraciət düyməsi mövcud razılıq və CV yükləmə formuna aparır. `COMPANY_NAME` public səhifənin başlığını təyin edir.


## Namizəd portalı və hüquqi nəzarətlər

- Public müraciət qəbul ediləndə şəxsi status portalı linki yaranır (`/status.html?token=...`).
- Namizəd portaldan əlavə sənəd yükləyə, HR-a sual göndərə və cavabı görə bilər.
- HR namizəd kartının **Portal** bölməsində əlavə sənədləri və sualları görür, cavabları göndərir.
- AI qiymətləndirməsinin xülasəsi və meyar izahları namizədin öz portalında göstərilir.
- Xarici AI xidmətlərinə ötürmə üçün ayrıca, könüllü razılıq tələb olunur. Razılıq yoxdursa CV `manual_review` statusunda qalır və AI növbəsinə daxil edilmir. HR/ZIP yükləməsində razılıq təsdiqi, email idxalında isə sonradan HR təsdiqi tələb olunur.
- Razılığın olmaması namizədin müraciətini avtomatik rədd etmir. HR CV-ni əl ilə nəzərdən keçirə bilər.
- `LEGAL_COMPLIANCE_AZ.md` istehsala buraxılışdan əvvəl şirkət tərəfindən tamamlanmalı hüquqi yoxlama siyahısıdır.
- `AI_DECISION_POLICY.md` AI nəticələrinin izahı və insan nəzarəti qaydalarını təsvir edir.

**Vacib:** `static/privacy.html` içindəki şirkət adı, VÖEN, ünvan, əlaqə emaili və saxlama müddəti placeholder-larını doldurun. Server ölkəsi, Google/Microsoft xidmət regionları, müqavilələr, sistemin dövlət qeydiyyatı və qanuni əsaslar hüquqşünas tərəfindən yoxlanılmadan layihəni qanuna tam uyğun hesab etməyin.
