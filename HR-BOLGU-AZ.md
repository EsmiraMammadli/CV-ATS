# Bir neçə HR arasında müsahibə bölgüsü (R5.2)

Avtomatik müsahibə (`auto_invite`) indi bir neçə HR arasında bölünə bilər. Defolt davranış **dəyişmir**: `AUTO_HR_STRATEGY=fixed` olduqda yenə bir HR (AUTO_HR_USERNAME, boşdursa təqvimi qoşulmuş ilk HR) işlədilir.

## Ayarlar (.env)

| Ayar | Defolt | Mənası |
|---|---|---|
| `AUTO_HR_STRATEGY` | `fixed` | `fixed` – bir HR; `round_robin` – növbə ilə (ən çoxdan avtomatik müsahibə almayan əvvəl); `least_loaded` – gələcəkdə ən az müsahibəsi olan; `earliest` – ən tez boş vaxtı olan |
| `AUTO_HR_POOL` | boş | Bölgüyə girən istifadəçi adları (vergüllə). Boşdursa: təqvimi qoşulmuş bütün aktiv **hr** rollu hesablar (admin daxil deyil; admin lazımdırsa adı bura yazın) |
| `HR_WEEKLY_LIMIT` | `0` | Bir HR üçün həftədə ən çox tutulmuş müsahibə (0 = limitsiz). Dolubsa vaxt növbəti həftədən axtarılır |
| `HR_BUFFER_MIN` | `0` | Eyni HR-ın müsahibələri və təqvim hadisələri arasında minimum fasilə (dəqiqə) |

## Qaydalar
- Namizəd yalnız **təqvimi qoşulmuş** HR-a təyin olunur. Hesabım → Google/Outlook qoşulmayıbsa o HR bölgüyə düşmür.
- Bir HR-ın təqvimi yoxlanmasa (xəta), o HR keçilir (fail closed), digərləri yoxlanır. Hamısının təqvimi xətalıdırsa "Təqvim yoxlanmadı" qaytarılır.
- Bölgü yalnız **ilk təyinatda** işləyir. Namizəd təyin olunmuş HR ilə qalır: yeni vaxt istəyi və boş vaxt qeydi də həmin HR-ın təqviminə görə həll olunur.
- Tarixçədə "Avtomatik vaxt seçildi: ..., HR: <ad>" sətri görünür.
- Pool boşdursa (heç kimin təqvimi qoşulmayıbsa) köhnə davranışa qayıdır.

## Tövsiyə
Əvvəlcə `fixed` ilə buraxın. İkinci HR əlavə olunub təqvimini qoşandan sonra `AUTO_HR_STRATEGY=round_robin` yazıb `docker compose restart app` edin.

## R5.3: ümumi təqvim, panel müsahibə, silinən hadisə

### Bir ümumi şirkət təqvimi (`SHARED_CALENDAR_USER`)
- Boşdursa: hər HR öz təqvimini qoşur (köhnə davranış).
- Ümumi təqvimi qurmaq: məsələn `SHARED_CALENDAR_USER=admin` yazın, sonra admin hesabı ilə **Hesabım → Təqvim** bölməsində şirkət təqvimini qoşun (məs. hr@şirkət Google və ya Outlook hesabı).
- Bütün müsahibə hadisələri bu ümumi təqvimə yazılır. Başlıqda müsahibəçinin adı olur, müsahibəçilər hadisəyə dəvətli olur və Google/Outlook dəvəti ilə öz təqvimlərində də görürlər.
- **Paralel müsahibə:** fərqli müsahibəçilər eyni saatda müsahibə apara bilər. Eyni müsahibəçi bir saatda yalnız bir müsahibə edə bilər (bazaya görə yoxlanır).
- Ümumi təqvimdəki ATS-dən kənar hadisələr (şirkət iclası, bayram) **hamını** bloklayır. ATS-in öz hadisələri yalnız öz müsahibəçilərini bloklayır.
- Şəxsi təqvim qoşmaq məcburi deyil; bölgüyə (`AUTO_HR_STRATEGY`) bütün aktiv HR-lar daxildir.
- Ümumi təqvim qoşulmayıbsa, avtomatik vaxt seçimi və təqvim yoxlaması dayanır (fail closed), Hesabım bölməsində xəbərdarlıq görünür.

### Panel müsahibə (HR hər dəvətdə əl ilə seçir)
- "Vaxt və status" bölməsində **Müsahibəçilər** siyahısından bir neçəsini işarələyin (ən çox 6).
- Əl ilə vaxt: seçilənlərdən biri həmin vaxtda başqa müsahibədədirsə, kim olduğu yazılır və dəvət göndərilmir.
- "Avtomatik boş vaxt seç": **hamısının** boş olduğu ilk vaxt seçilir.
- Heç kim seçilməsə: əl ilə vaxtda — siz; avtomatik vaxtda — HR bölgüsü (`AUTO_HR_STRATEGY`), əvvəlki kimi.
- Namizəd "uyğun deyil" deyib boş vaxtlarını yazsa, yeni vaxt **eyni panel** ilə tapılır və bildiriş bütün müsahibəçilərə gedir.

### Təqvimdən əl ilə silinən hadisə (`CALENDAR_DELETED_CHECK_MIN`, standart 15)
- Sistem 15 dəqiqədən bir gələcək təsdiqlənmiş müsahibələrin hadisələrini yoxlayır.
- Hadisə silinibsə (və ya təqvimdə ləğv edilibsə): müsahibə **"Ləğv edilib — hadisə təqvimdən əl ilə silindi"** olur, tarixçəyə yazılır, müsahibəçilərə məktub gedir. Namizədə avtomatik məktub getmir: HR qərar verir.
- Təqvim xidmətinin müvəqqəti xətası (5xx, şəbəkə) heç nəyi dəyişdirmir.

## Hələ yoxdur
- Müsahibəçiyə rol/vakansiyaya görə avtomatik təyinat (sahibin qərarı: əvvəlki kimi qalır).
