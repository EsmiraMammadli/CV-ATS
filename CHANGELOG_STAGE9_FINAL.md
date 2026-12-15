# Stage 9 — Dəyişikliklər (220 avtomatik test keçdi)

## Düzəlişlər
- Calendar əməliyyatları indi dərhal işləyir (`durable.kick`), server lifespan-ından asılı deyil. Əvvəlki ZIP-də 6 test uğursuz idi (5 Calendar + Offer retry); testlər yeni retry məntiqinə uyğunlaşdırıldı.
- `create_schedule` və `set_stage` request-dən ayrıldı (`_create_schedule`, `apply_stage`) ki, sistem özü çağıra bilsin.
## Yeni
- **Avtomatik boş vaxt** (`autoflow.py`): HR iş günü/saatı + digər müsahibələr + Google/Outlook təqvimi yoxlanır, ilk boş vaxt seçilir; "Avtomatik boş vaxt seç və dəvət göndər" düyməsi. Təqvim yoxlanmasa əməliyyat dayanır (fail closed).
- **CV uğurlu → Interview → avtomatik dəvət** (`AUTO_PLAN`).
- **Yeni vaxt istəyi avtomatik təsdiq**: namizədin təklif etdiyi vaxt iş saatındadırsa və boşdursa dərhal təsdiqlənir, Calendar yenilənir, namizədə təsdiq məktubu gedir; əks halda HR-a gedir (əvvəlki kimi).
- **Nəticə → mərhələ** (`AUTO_DECISIONS`): threshold keçsə Offer (məktub, qəbul/imtina linki), keçməsə Rejected (məktub), iştirak etməyibsə Rejected (diskvalifikasiya). Müsahibələr tabında "İştirak etmədi" düyməsi və "Mərhələ" sütunu.
- Hamısı `.env` ilə söndürülür; tarixçədə "sistem (avtomatik)" yazılır, HR istənilən mərhələni dəyişə bilər.
## Diqqət
`AI_DECISION_POLICY.md` hələ "sistem avtomatik Rejected etmir" deyir. Bu sənəd və namizədlərə açıqlama mətni yeni davranışa uyğun yenilənməli, hüquqşünas tərəfindən baxılmalıdır.
