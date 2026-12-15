# Mərhələ 7 — hüquqi nəzarətlər və AI qərarlarının izahı

## Tətbiq edilənlər
- Xarici AI xidmətlərinə/transsərhəd ötürməyə ayrıca, könüllü razılıq.
- Razılıq yoxdursa public, HR, ZIP və email mənbəli CV-lər `manual_review` statusunda qalır; xarici AI növbəsinə göndərilmir.
- HR upload və ZIP import yalnız namizədin ayrıca razılığının əvvəlcədən alındığını təsdiqləyən checkbox ilə AI emalına başlaya bilər.
- Email qutusundan idxal edilən CV-lər avtomatik AI-yə göndərilmir; HR namizəd kartında razılıq sübutunun istinadını qeyd etməlidir.
- Razılıq geri götürüldükdə gələcək AI emalı dayandırılır; iş prosesi mümkün mərhələlərdə razılığı yenidən yoxlayır.
- Talent pool embedding-i üçün həm talent-pool, həm də xarici AI ötürmə razılığı tələb olunur. Razılıq qeydi olmayan köhnə embedding-lər silinir.
- Məlumatlara baxış/surət, düzəliş, silmə, işlənməyə etiraz və razılıqdan imtina sorğuları üçün namizəd interfeysi.
- AI meyarları, izahlar, etibarlılıq və ilkin `Shortlisted` işarəsinin təsiri üçün izah endpoint-i.
- Azərbaycan Respublikasının “Fərdi məlumatlar haqqında” Qanunu üzrə şirkət tərəfindən tamamlanmalı yoxlama siyahısı və AI qərar siyasəti.

## Yoxlama
- `python -m pytest -q`: 163 passed.
- Python `compileall`: passed.
- JavaScript `node --check`: passed.

## İstehsala buraxılışdan əvvəl
- `static/privacy.html` içində şirkət adı, VÖEN, hüquqi ünvan, əlaqə emaili və real saxlama müddətlərini doldurun.
- Server/backup regionu, Google/Microsoft regionları və müqavilələri, sistemin dövlət qeydiyyatı/istisnası və hər bir ingestion axınının hüquqi əsasını Azərbaycan hüquqşünası ilə təsdiqləyin.
- Bu ZIP canlı serverə deploy edilməyib; deploy-dan əvvəl backup götürün və `.env`-i serverdə olduğu kimi saxlayın.
