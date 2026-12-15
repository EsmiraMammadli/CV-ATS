# AI qərarlarının izahı və insan nəzarəti

## Prinsip
Standart `AUTO_DECISIONS=0` rejimində HR müsahibə balını və tövsiyəni nəzərdən keçirir, iş təklifini və ya rəddi təsdiqləyir. HR son təsdiqlənmiş, vaxtı bitmiş müsahibədə iştirak edilmədiyini qeyd etdikdə sistem namizədi Rejected mərhələsinə keçirir və nəticə məktubunu göndərməyə çalışır. Dəyişdirilmiş vaxt üçün köhnə qeyddən bu əməliyyat mümkün deyil.

## Namizədə açıqlananlar
- AI-nin istifadə olunması və hansı məqsədlə istifadə edilməsi.
- AI nəticəsinin səhv və natamam ola bilməsi.
- Namizədin öz portalında mövcud olduqda xülasə, meyarlar, dəlil və izahları görməsi.
- HR-dan insan tərəfindən yenidən baxış tələb etmək imkanı.

## HR üçün
- Meyar üzrə bal, AI səbəbi, CV-dən dəlil və etibarlılıq səviyyəsi saxlanılır.
- Məlumat çatışmırsa və ya model/strukturlaşdırılmış yoxlama ziddiyyətlidirsə, etibarlılıq aşağı salınır və əllə yoxlama tələb olunur.
- HR qərarı, səbəbi və müəllifi tarixçədə qeyd edilməlidir.
- Avtomatik dəvət açıq olduqda yüksək uyğunluqlu namizəd Interview mərhələsinə keçə bilər.
- Köhnə qurğularda açıq şəkildə aktivləşdirilmiş `AUTO_DECISIONS=1` müsahibə nəticəsindən Offer/Rejected keçidi yaradır. Standart HR təsdiqi siyasəti üçün 0 saxlanılır.

## HR yoxlama qaydası
1. AI xülasəsini CV-nin ilkin sənədi ilə müqayisə edin.
2. Hər mütləq tələb üçün göstərilən dəlilin CV-də olub-olmadığını yoxlayın.
3. OCR natamamlığı, prompt injection, model və qayda mühərriki ziddiyyəti kimi xəbərdarlıqları araşdırın.
4. Namizədin bacarığını CV-də olmayan fərziyyələrlə qiymətləndirməyin.
5. Qərarı yalnız işlə əlaqəli, əvvəlcədən elan edilmiş meyarlara əsaslandırın.
6. Namizədin sorğusu olduqda qərarı insan tərəfindən yenidən nəzərdən keçirin və aydın izah verin.

Bu siyasət şirkətin HR qaydaları, ayrı-seçkiliyin qarşısının alınması və qüvvədə olan Azərbaycan qanunvericiliyi ilə uyğunlaşdırılmalıdır.
