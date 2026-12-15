# Stage 9 — Deploy

Dəyişikliklər: bax `CHANGELOG_STAGE9_FINAL.md`. Mövcud `.env`, SECRET_KEY, Docker volumes və domen saxlanılır.

## Serverdə (ubuntu@cv-ats-1)
```
cd ~
cp -r cv-ats-final cv-ats-final.bak-$(date +%F)          # kod ehtiyatı
docker compose -f cv-ats-final/docker-compose.yml exec app python backup.py 2>/dev/null || true
# yeni ZIP-i yüklədikdən sonra:
unzip -o cv-ats-stage9-final.zip -d ~/cv-ats-new
rsync -a --exclude '.env' --exclude 'data' ~/cv-ats-new/cv-ats-final/ ~/cv-ats-final/
cd ~/cv-ats-final && docker compose up -d --build
docker compose ps && curl -s https://cvats-esmira.duckdns.org/healthz
```
Yeni parametrlər `.env`-də yoxdursa, defoltlar aktivdir (bax `.env.example` sonu). Avtomatikanı söndürmək üçün `.env`-ə məs. `AUTO_DECISIONS=0` yazıb `docker compose up -d` edin.

## Əl ilə yoxlama (canlı)
1. HR hesabında Calendar qoşulub olsun.  2. Test namizədi Interview mərhələsinə keçirin → "Avtomatik boş vaxt seç" düyməsi.  3. Namizəd linkində "Uyğun deyil" + yeni vaxt.  4. Müsahibələr tabında nəticə / "İştirak etmədi".  5. Offer və Rejected məktubları gəlir.

## Məlum məhdudiyyətlər
SMTP/Calendar provayderi cavab verməzdən əvvəl proses dayanarsa dublikat mümkündür. Canlı Gemini/SMTP/Calendar, PostgreSQL, Outlook və yük testi aparılmayıb. Offer email probleminin canlı səbəbi hələ məlum deyil (ehtimallar: SMTP qoşulmayıb → "skipped", 24 saatda 5 məktub limiti, namizəd emaili yoxdur).
