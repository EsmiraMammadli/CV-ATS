# Production buraxılışı və geri dönüş

> **R3 (10 dekabr 2026):** aşağıdakı əl ilə əmrlərin yerinə hazır, sınaqdan keçmiş skriptlərdən istifadə edin:
> `scripts/prod/preflight.sh` (yalnız oxuyur) → `scripts/prod/rehearse.sh` (canlıya toxunmadan məşq) →
> `scripts/prod/deploy.sh` (təsdiqlə) → lazım olsa `scripts/prod/rollback.sh [--with-data]`.
> Addım-addım izah: paketin kökündəki YEKUN-AZ.md. Aşağıdakı mətn əvvəlki (R2) əl ilə prosedurdur və istinad üçün saxlanılıb.

2026-12-07 buraxılışı üçün tətbiq və məlumat bərpası fərqli əməliyyatlardır. Sintetik SQLite və PostgreSQL bazaları üçün yeni dekoderlə şifrəli nüsxədən bərpa yoxlanıb. Production snapshot-ı, mövcud ARM64 image, real domen və həmin serverdə geri dönüş ayrıca məşq tələb edir. Aşağıdakı canlı əmrlər yalnız sahibin ayrıca production təsdiqindən sonra icra olunur.

## Staging mərhələsi

1. STAGING-HTTPS-AZ.md üzrə provayder və istifadəçi qəbul yoxlamalarını yekunlaşdırın. Təqvimlərdə yaradılan test hadisələrinin silindiyini yoxlayın. Büdcə üçün qorunan ayrıca volume-u saxlayın.
2. Mövcud production .env-də DOMAIN/PUBLIC_BASE_URL, SECRET_KEY və ya /data/.secret_key, BACKUP_ENCRYPTION_KEY, SMTP, OAuth, HR hesabı, UTC+4, AUTO_DECISIONS=0 yoxlanır. `python scripts/check_config.py /private/path/.env` yalnız işarələnmiş parametr adlarını göstərir. SQLite olan mühitdə read-only DB yolu əlçatan olduqda --check-hr istifadə edin. Skript DB_PATH göstərilməyibsə /data/ats.db seçir. Real env şablonla əvəz edilmir.
3. Serverdə ayrıca texniki qulluq pəncərəsi, diskin boş yeri, açar escrow-su və iki rol üzrə giriş təsdiqlənir. Restore üçün şifrəli nüsxə, açılmış arxiv, əvvəlki və yeni uploads/DB eyni müddətdə diskdə yerləşə bilməlidir. OCI açarı serverdən kənar qorunan anbarda ayrıca saxlanmalıdır.
4. Əvvəlki tətbiq image ID-si ilə birlikdə əvvəlki Compose, .env və Caddyfile saxlanır. Live projekt adı volume seçimində həlledicidir. Serverin özündə owner-only kataloq istifadə edin. Məzmunu çata və buraxılış ZIP-inə əlavə etməyin.

## Təsdiqdən sonra production snapshot

Aşağıdakı yol mövcud SQLite/thread deployment üçündür. Redis/RQ və ya PostgreSQL aktivdirsə, əvvəlcə bütün yazan proseslərin siyahısı və həmin DB üçün ayrıca snapshot tələb olunur. Bütün yazılar dayandıqdan sonra SQLite DB və uploads eyni zaman nöqtəsinə aiddir. Başqa instansiyalar və IMAP worker-lərin də dayandığı təsdiqlənməlidir.

```bash
set -euo pipefail
cd "$HOME/cv-ats-final"
umask 077
snap=$(mktemp -d "$HOME/cvats-before-release.XXXXXXXX")
cid=$(docker compose ps -q app)
test -n "$cid"
image=$(docker inspect --format '{{.Image}}' "$cid")
project=$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$cid")
printf '%s\n' "$image" > "$snap/app-image.id"
printf '%s\n' "$project" > "$snap/project"
docker inspect --format '{{range .Mounts}}{{println .Destination .Name}}{{end}}' "$cid" > "$snap/mounts"
docker image save "$image" | gzip -1 > "$snap/app-image.tar.gz"
# Mənbə, konfiqurasiya və həmin anda istifadə olunan .env yalnız sahibə açıq snapshot-da qalır.
tar --exclude='./.git' --exclude='./.venv*' --exclude='./uploads' --exclude='./backups' --exclude='./data' -czf "$snap/previous-source.tgz" .
docker compose stop app
# /data bütöv götürülür. Buraya uploads, .secret_key və SQLite sidecar-ları da daxildir.
# Snapshot qovluğu owner-only və serverin şifrəli/private diskində qalmalıdır.
docker run --rm --network none --volumes-from "$cid:ro" --entrypoint tar "$image" -C /data -czf - . > "$snap/data.tgz"
tar -tzf "$snap/data.tgz" >/dev/null
(cd "$snap" && sha256sum app-image.tar.gz previous-source.tgz data.tgz > SHA256SUMS && sha256sum -c SHA256SUMS)
```

Əgər snapshot və ya yoxlama alınmasa yeni tətbiqi açmayın. Bu nöqtədə köhnə image/config hələ yerindədir və `docker compose start app` ilə əvvəlki xidmət qaldırıla bilər. Bu lokal tam-volume snapshot-ı şifrəli gündəlik backup-dan fərqlidir və production məxfi məlumatlarını ehtiva edir. Onu qorunmayan diskə və ya xarici saxlanca köçürməyin.

## Serverdə məşq və keçid

Snapshot yazan servislərdən ayrılmış yeni volume-a açılır. Aşağıdakı məşq production volume-una yazmır. Məşq zamanı köhnə app və yeni app real SMTP/OAuth/Oracle açarları ilə qaldırılmır. SQLite integrity, xarici açarlar və uploads fayllarının yerləşməsi yoxlanır. Arxiv /data məzmunundan yaradılmış olmalıdır.

```bash
drill="cvats-restore-drill-$(date +%s)-$$"
docker volume create "$drill" >/dev/null
docker run --rm -i --network none -v "$drill:/restore" --entrypoint tar "$image" -C /restore -xzf - < "$snap/data.tgz"
docker run --rm -i --network none -v "$drill:/data:ro" --entrypoint python "$image" - <<'PY'
import sqlite3, pathlib
db = sqlite3.connect('file:/data/ats.db?mode=ro',uri=True)
assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
assert db.execute('PRAGMA foreign_key_check').fetchone() is None
for path, in db.execute("SELECT stored_path FROM candidates WHERE stored_path IS NOT NULL AND stored_path<>''"):
    assert pathlib.Path(path).is_file(), "CV file missing: investigate on private server"
print("Snapshot DB and referenced CV files verified")
PY
```

Yeni buraxılış ayrıca kataloqa açılır. Mövcud .env həmin kataloqa mode 600 ilə sahib tərəfindən kopyalanır, əvvəlki project adı `-p "$project"` ilə verilir, mövcud Compose volume adları snapshot-dakı mounts ilə tutuşdurulur. Caddy dəyişmədiyindən yalnız app yenilənir.

```bash
# new_release əvvəlcədən çıxarılmış YENİ cv-ats-final qovluğunun tam yoludur.
: "${new_release:?}"
test "$new_release" != "$HOME/cv-ats-final"
install -m 600 "$HOME/cv-ats-final/.env" "$new_release/.env"
cd "$new_release"
docker compose -p "$project" config --quiet
docker compose -p "$project" up -d --build --no-deps --wait app
```

Yazıları açmazdan əvvəl HTTPS health, admin/HR login, mövcud məlumatın görünməsi, outbox, queue və backup age yoxlanır. İlk canlı gündəlik backup və lifecycle silinməsi tarix/saatla ayrıca qeydə alınır.

## Geri dönüş

Yazıları yenidən dayandırın. Yeni mərhələdə qəbul edilmiş CV və cavablar varsa əvvəlcə yeni vəziyyətin ayrıca snapshot-ını saxlayın və onları köhnə bazaya uzlaşdırmaq üçün sahib qərarını alın. Əvvəlki DB snapshot-ını yeni yazıların üstünə açmayın. Köhnə image-i yoxlanmış, ayrıca restore volume-u ilə işlədin. Orijinal volume saxlanılır.

```bash
cd "$new_release"
docker compose -p "$project" stop app
(cd "$snap" && sha256sum -c SHA256SUMS)
mkdir "$snap/previous"
tar -xzf "$snap/previous-source.tgz" -C "$snap/previous"
docker image inspect "$image" >/dev/null 2>&1 || gzip -dc "$snap/app-image.tar.gz" | docker image load
tag="cvats-rollback:$(date +%s)"
docker image tag "$image" "$tag"
cd "$snap/previous"
cat > "$snap/rollback.yml" <<YAML
services:
  app:
    image: $tag
volumes:
  ats-data:
    external: true
    name: $drill
YAML
docker compose -p "$project" -f docker-compose.yml -f "$snap/rollback.yml" config --quiet
docker compose -p "$project" -f docker-compose.yml -f "$snap/rollback.yml" up -d --no-build --no-deps --wait app
```

Restore volume-u artıq işlək volume-dur və silinməməlidir. Sonrakı deploy əmrlərində də həmin volume seçimi qorunmalıdır. Geri dönüşdən sonra yeni şifrəli arxivləri oxumaq üçün Stage 10 backup_crypto.py və uyğun Python mühitini saxlayın. Köhnə tətbiqin yeni şifrəli arxivləri oxuya bildiyi fərz edilmir. Host restartı ayrıca təsdiq olunan əməliyyatdır.
