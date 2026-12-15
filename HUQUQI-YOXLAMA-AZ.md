# Şəxsi məlumatlar: hüquqi yoxlama siyahısı (CV ATS üçün)

> **Bu sənəd hüquqi məsləhət deyil.** Mətn açıq mənbələrə əsasən hazırlanıb (2026-12-14). Mənbələr arasında fərqlər var və qanun yenilənmə mərhələsindədir. Production-da real namizəd məlumatı ilə işləməzdən əvvəl Azərbaycan hüququ üzrə hüquqşünasa təsdiq etdirin.

Əvvəlki `LEGAL_COMPLIANCE_AZ.md` sənədi ilə birlikdə oxuyun.

## 1. Qanunvericilik və tənzimləyici

| Mövzu | Mənbələrdə deyilən |
|---|---|
| Əsas qanun | "Şəxsi məlumatlar haqqında" Qanun, 11 may 2010, № 998-IIIQ, sonradan dəyişikliklərlə. Nazirlər Kabinetinin qərarları (məlumatların qorunması tələbləri, informasiya sistemlərinin qeydiyyatı) onu tamamlayır. Mənbə: [DataGuidance](https://www.dataguidance.com/notes/azerbaijan-data-protection-overview) |
| Tənzimləyici | Rəqəmsal İnkişaf və Nəqliyyat Nazirliyi (keçmiş Nəqliyyat, Rabitə və Yüksək Texnologiyalar Nazirliyi). Mənbələr: [VLO](https://vlolawfirm.com/tpost/azerbaijan-data-protection), [DataGuidance](https://legacy.dataguidance.com/jurisdiction/azerbaijan) |
| Yenilənmə | 2026-cı ilin fevralında rəsmilər GDPR-a yaxın yeni yanaşmanın hazırlandığını və "yaxın gələcəkdə" qəbul ediləcəyini bildiriblər. Mənbə: [Report.az, 25.02.2026](https://report.az/en/ict/azerbaijan-developing-new-approach-to-personal-data-protection). **Deploydan əvvəl qəbul olunub-olunmadığını yoxlayın** |
| Konvensiya 108 | Azərbaycan Avropa Şurasının 108 saylı Konvensiyasına 2009-da qoşulub. Mənbə: [AzerNews](https://www.azernews.az/nation/253605.html) |

## 2. Xaricə ötürmə (cross-border) — bu sistemdə harada baş verir

Qanuna görə xaricə ötürməyə icazə verilir, əgər:
- milli təhlükəsizliyə təhlükə yaratmırsa;
- qəbul edən ölkə Azərbaycan qanununa bərabər qoruma səviyyəsi təmin edirsə.

Belə qoruma yoxdursa, ötürmə subyektin razılığı ilə və ya həyatı/sağlamlığı qorumaq üçün mümkündür. Mənbə: [Chambers, Investing In 2026](https://gpg-pdf.chambers.com/investing-in-2026/47/).

Bir hüquq firmasının icmalına görə ([VLO](https://vlolawfirm.com/tpost/azerbaijan-data-protection)):
- Nazirlik "adekvat" ölkələrin siyahısını aparır;
- 108 saylı Konvensiyanın tərəfləri adətən adekvat sayılır;
- bəzi ötürmələrdən əvvəl Nazirliyə bildiriş lazımdır.

Bu detalları başqa mənbə ilə təsdiq edə bilmədim, ona görə hüquqşünasla yoxlayın.

| CV ATS-də məlumat axını | Hara gedir | Sistemdəki qoruma | Hüquqşünasa sual |
|---|---|---|---|
| Server və baza (Oracle Cloud) | Serverin regionu Oracle konsolunda göstərilir. Azərbaycandan kənardırsa, bütün CV-lər xaricdə saxlanır | Disk serverdədir, backup şifrələnir | Region ölkəsi adekvatdırmı? Bildiriş lazımdırmı? |
| AI analizi (Google Gemini) | Google serverləri (ABŞ şirkəti) | Yalnız namizədin **xaricə ötürmə razılığı** varsa | Razılıq mətni kifayətdirmi? |
| Namizədin boş vaxt qeydinin AI ilə oxunması (Gemini) | Google serverləri (ABŞ şirkəti) | **Sahibin qərarı ilə razılıqdan asılı olmayaraq HƏMİŞƏ** göndərilir. Yalnız qeyd mətni gedir: ad, email və CV getmir. Namizəd qeydə özü şəxsi məlumat yaza bilər. Söndürmək üçün `AUTO_AVAILABILITY_AI=0` | Razılıqsız ötürmə üçün hüquqi əsas varmı? Namizəd səhifəsinə xəbərdarlıq lazımdırmı? |
| OCR (Azure Document Intelligence) | Azure regionu (endpoint-də görünür) | Yalnız razılıq olanda | Region adekvatdırmı? |
| Semantik axtarış (Gemini embedding) | Google | **Söndürülüb.** Açılsa da yalnız talent-pool və xaricə ötürmə razılığı olan namizədlər üçün işləyir | Açmaq istəsəniz ayrıca razılıq lazımdırmı? |
| Email (Brevo SMTP) | Brevo (Fransa, AB) | Yalnız namizədin email-i və məktub mətni | — |
| Təqvim (Google / Microsoft) | HR-ın öz təqvimi | Hadisədə namizədin adı/vakansiya ola bilər | HR təqvimində namizəd adının görünməsi qəbul ediləndirmi? |
| Sentry (xəta izləmə) | sentry.io (ABŞ və ya AB regionu) | Kod yalnız təhlükəsiz sahələri göndərir: namizəd məlumatı, sorğu məzmunu, cookie və başlıq getmir | Sentry layihəsini **AB regionunda** (de.sentry.io) yaratmaq tövsiyə olunur |

## 3. Yoxlama siyahısı (deploydan əvvəl)

- [ ] **Qeydiyyat.** Mənbələr fərqlənir. DataGuidance "informasiya sisteminin" Nazirlikdə qeydiyyatından yazır. VLO isə "operatorların dövlət reyestri"ndən yazır. Hansının sizə aid olduğunu hüquqşünasdan soruşun.
- [ ] **Razılıq mətnləri.** Public müraciət formundakı razılıq və xaricə ötürmə razılığı. Qeyd: VLO-ya görə razılıq yazılı və ya ekvivalent elektron formada, konkret və sənədləşdirilmiş olmalıdır.
  - Sistem razılığın tarixini saxlayır: `crossborder_consent_at`, `talent_consent_at`.
- [ ] **Saxlama müddəti.** `.env`-də `RETENTION_DAYS` (indi 180 gün) və `TALENT_RETENTION_DAYS` (365 gün). Rədd edilmiş namizədlərin CV-si nə qədər saxlanır?
  - Sistemdə avtomatik silmə var. Müddəti hüquqşünas və HR təsdiq etməlidir.
- [ ] **Səbət.** HR-ın sildiyi namizəd `TRASH_DAYS` (30) gün Səbətdə saxlanılır, sonra avtomatik silinir. Namizədin öz silinmə sorğusu Səbətdəkini də dərhal silir. 30 günün qəbul edilən olub-olmadığını hüquqşünasla təsdiqləyin.
- [ ] **Subyektin hüquqları.** Namizəd portalında öz məlumatına baxmaq və silinmə sorğusu var (`my-data.html`). VLO-ya görə cavab müddəti 30 gündür.
- [ ] **Sızma bildirişi.** Kim, kimə, nə vaxt bildirir? VLO-ya görə zərər ehtimalı olan sızma barədə Nazirliyə gecikmədən bildiriş verilməlidir.
  - Sistemdə audit jurnalı (`/api/activity`) və Sentry var.
- [ ] **Oracle Object Storage backup.** Hazırda söndürülüb (`BACKUP_OCI_ENABLED=0`). Açmaqdan əvvəl:
  1. bucket-in regionunu yoxlayın;
  2. şifrələmə açarını parol menecerində saxlayın;
  3. bu yoxlama siyahısını həmin region üçün də keçin.
- [ ] **Azure (Microsoft giriş/təqvim) tətbiqi.** Staging-də istifadə olunan Azure tətbiqi başqa təşkilatın (universitetin) tenant-ındadır. Production üçün öz tenant-ınızda ayrıca tətbiq yaradın.
