# Azərbaycan üzrə fərdi məlumatlar — istehsala buraxılış yoxlama siyahısı

Bu sənəd CV-ATS-in texniki nəzarətlərini və şirkətin tamamlamalı olduğu hüquqi/idarəetmə işlərini ayırır. Bu sənəd hüquqi rəy deyil və qanuna tam uyğunluq zəmanəti vermir.

## Qanuni baza və mənbələr
- Azərbaycan Respublikasının **“Fərdi məlumatlar haqqında” Qanunu**: https://frameworks.e-qanun.az/19/f_19675.html
- Qanunun 5-ci maddəsi fərdi məlumatların mühafizəsi və konfidensial məlumatlara çıxışla bağlı tələbləri müəyyən edir.
- 7-ci maddə subyektin hüquqları, o cümlədən informasiya texnologiyaları ilə işlənməyə etiraz və şikayət hüquqları ilə bağlıdır.
- 13-cü maddə məlumatların verilməsi və razılığın geri çağırılması məsələlərini, 14-cü maddə transsərhəd ötürməni tənzimləyir.
- 15-ci maddədə fərdi məlumat informasiya sistemlərinin dövlət qeydiyyatı tələbi və istisnalar nəzərdə tutulur. Şirkət konkret sistem üçün istisnanın tətbiqini hüquqşünasla yoxlamalıdır.

## Şirkət tərəfindən mütləq tamamlanmalı
- [ ] Məlumatların mülkiyyətçisi/operatoru olan hüquqi şəxsin tam adı, VÖEN-i, ünvanı və əlaqə emaili `static/privacy.html`-ə daxil edilsin.
- [ ] Şirkət bu sistemə görə mülkiyyətçi/operator rolunu və məsul şəxsi yazılı müəyyən etsin.
- [ ] Fərdi məlumat informasiya sisteminin dövlət qeydiyyatının tələb olunub-olunmadığı, istisnalar və tələb olunan təhlükəsizlik sənədləri yoxlanılsın.
- [ ] Hostinq provayderinin hüquqi şəxsi, server ölkəsi/regionu, backup regionu və giriş imkanları sənədləşdirilsin.
- [ ] Google Gemini və Microsoft Azure üçün istifadə olunan konkret hesab, xidmət regionu, müqavilə/DPA, saxlanma və model təlimi şərtləri yoxlanılsın.
- [ ] Xarici AI xidmətlərinə ötürmənin hüquqi əsası və transsərhəd ötürmə şərtləri, o cümlədən lazım olduqda ayrıca razılıq, hüquqşünas tərəfindən təsdiqlənsin.
- [ ] HR tərəfindən birbaşa yüklənən CV-lərin AI xidmətlərinə ötürülməsi üçün ayrıca hüquqi əsas və namizədə verilən bildiriş müəyyən edilsin. HR yükləmə və ZIP idxalındakı təsdiq checkbox-u razılığın özünü yaratmır; yalnız əvvəlcədən alınmış razılığın sənədləşdirildiyini HR tərəfindən təsdiqləyir.
- [ ] Məqsəd, məlumat kateqoriyaları, alan tərəflər, saxlama müddəti və subyekt hüquqları üzrə məlumat reyestri hazırlansın.
- [ ] 180 günlük standart saxlama müddəti və talent-pool müddəti biznes/hüquqi ehtiyacla təsdiqlənsin; `RETENTION_DAYS` və `TALENT_RETENTION_DAYS` uyğunlaşdırılsın.
- [ ] Namizədin məlumatlara baxış/surət, düzəliş, silmə, etiraz və emalı dayandırma sorğularını şəxsiyyət yoxlaması ilə cavablandırmaq üçün daxili prosedur və məsul şəxs təyin edilsin.
- [ ] Məlumat pozuntusu/insident planı, bildiriş meyarları, ehtiyat nüsxənin saxlanması və bərpa zamanı silinmiş məlumatın geri qayıtmamasına dair prosedur hazırlansın.
- [ ] HR əməkdaşları üçün məxfilik öhdəliyi, rol əsaslı giriş, işdən ayrılan əməkdaşın girişinin bağlanması və periodik giriş auditi təmin edilsin.
- [ ] Privacy səhifəsindəki bütün kvadrat mötərizəli placeholder-lar doldurulmadan istehsalda hüquqi bildiriş kimi istifadə edilməsin.

## Tətbiqdə mövcud texniki nəzarətlər
- Public müraciətdə şəxsi məlumatların işlənməsi razılığı ayrıca tələb olunur.
- Talent pool razılığı ayrıca və könüllüdür.
- Xarici AI xidmətlərinə ötürmə ayrıca və könüllüdür. Razılıq yoxdursa CV hansı kanaldan daxil olmasından asılı olmayaraq `manual_review` statusunda qalır və AI növbəsinə daxil edilmir.
- HR yükləməsi və ZIP idxalında HR yalnız namizədin ayrıca razılığını aldığını və sənədləşdirdiyini təsdiqlədikdə AI növbəsi aktivləşir. Email qutusundan idxal edilən CV-lər avtomatik AI-yə göndərilmir; HR razılığı yoxlayıb namizəd kartında sənəd/reyestr istinadı ilə təsdiqləməlidir.
- Razılıq yoxdursa namizədin CV-si HR tərəfindən əl ilə nəzərdən keçirilə bilər; müraciət sırf AI razılığı olmadığına görə rədd edilmir.
- Namizəd AI/transsərhəd ötürmə razılığını `/my-data.html` vasitəsilə geri götürə bilər; bundan sonra gələcək AI emalı dayandırılır. Eyni səhifədən məlumatlara baxış/surət, düzəliş və işlənməyə etiraz sorğuları da göndərilə bilər; bunlar HR tərəfindən şəxsiyyət yoxlanıldıqdan sonra əl ilə cavablandırılır. Emal davam edərkən razılıq geri götürülərsə sistem mümkün mərhələlərdə işi dayandırır.
- Namizəd portalında status, əlavə sənəd yükləmə və HR-a sual göndərmə mövcuddur.
- HR cavabları və portal sənədləri namizədin tarixçəsində qeydə alınır.
- Namizədin əlavə sənədləri namizəd silinəndə əlaqəli fayllarla birlikdə silinir.
- HR qərarları və mərhələ dəyişiklikləri istifadəçi/vaxt tarixçəsi ilə saxlanılır.

## Qalan texniki/hüquqi məhdudiyyət
Razılığın geri götürülməsi gələcək ötürməni dayandırır. Artıq Google/Microsoft kimi xidmətlərə ötürülmüş məlumatın provayder sistemlərindən silinməsi provayder müqaviləsi, regionu və saxlanma qaydalarından asılıdır; bu tətbiq həmin provayderlərdə silinməni avtomatik təsdiqləmir.
