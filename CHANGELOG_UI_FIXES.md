# UI düzəlişləri — 2026-11-27

## Naviqasiya
- HR və admin yan menyusu ayrıca şaquli scroll alır; menyu elementləri viewport-un altında kəsilmir.
- Mobil görünüşdə menyu sənəd axınında qalır və səhifə ilə birlikdə aşağı sürüşür.
- Dar ekranlarda əsas grid, formalar və modal pəncərələr daşmadan uyğunlaşır.

## Məxfilik tələbləri
- Sorğular yüklənərkən loading vəziyyəti göstərilir.
- API xətası boş siyahı kimi göstərilmir; xəta və yenidən yoxlama düyməsi görünür.
- Boş siyahıda açıq və son 90 günə aid sorğunun olmadığını aydın bildirir.
- Yenilə düyməsi əlavə edildi; mətn bütün dəstək olunan sorğu növlərini əhatə edir.

## Təqvim
- Google Calendar və Outlook OAuth server parametrləri qurulmayıbsa, UI bunu açıq bildirir.
- Tələb olunan `.env` dəyişənləri və domenə uyğun callback URL-lər göstərilir.
- OAuth client açarlarının brauzerə daxil edilməməsi barədə xəbərdarlıq əlavə edilib.

## Yoxlama
- `python -m pytest -q`: 163 passed.
- `node --check` ilə `static/index.html` inline JavaScript sintaksisi yoxlanılıb.
- Real Google/Microsoft OAuth bağlantısı bu mühitdə yoxlanılmayıb; provayder client ID/secret tələb edir.
