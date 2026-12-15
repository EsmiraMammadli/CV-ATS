# Eyni Oracle serverində məhdud staging HTTPS

Bu prosedur yalnız staging üçündür. Production Caddy, app, .env və volume-ları işlək qalır. Compose layihəsinin adı cvats-provider-staging-dir. Yeni SQLite, uploads, test büdcəsi və TLS açarları ayrıca volume-lardadır. ATS yalnız 127.0.0.1:18443 üzərindən açılır. Staging sahibi Docker əmrlərini öz hesabından icra edir. Test operatoru yalnız tunel və tətbiqin test hesabından istifadə edir.

## 1. Server sahibi üçün hazırlıq

Yeni ZIP-i Windows Downloads qovluğuna endirin. PowerShell-də serverə yalnız ZIP-i köçürün.

```powershell
scp -i "$HOME\Downloads\<ssh-acariniz>.key" "$HOME\Downloads\CV-ATS-Stage10.zip" ubuntu@<SERVER_IP>:~/
ssh -i "$HOME\Downloads\<ssh-acariniz>.key" ubuntu@<SERVER_IP>
```

Sonrakı əmrlər Ubuntu terminalı üçündür. Arxivi yeni qovluğa çıxarın. cd uğursuz olsa dayanın.

```bash
set -eu
umask 077
release=$(mktemp -d "$HOME/cvats-provider-release.XXXXXXXX")
unzip -tq "$HOME/CV-ATS-Stage10.zip"
unzip -q "$HOME/CV-ATS-Stage10.zip" -d "$release"
cd "$release/cv-ats-final"
export STAGE_DOMAIN=cvats-staging-esmira.duckdns.org
export STAGE_ENV_FILE="$HOME/.cvats-provider-staging.env"
# Mövcud .env.stage10 ünvanını dəqiqləşdirin. Yalnız fayl adı çıxır.
find "$HOME/stage10-check" "$HOME/cv-ats-final" -maxdepth 3 -name .env.stage10 -type f
```

Tapılmış yolu aşağıdakı əmrdə istifadə edin. Mənbə faylını bütöv kopyalamayın. Skript yalnız açıq siyahıdakı provayder parametrlərini seçir, ayrıca staging SECRET_KEY yaradır və mövcud çıxış faylını əvəz etmir. Staging admin parolunu öz parol menecerinizdə saxlayın. Test alıcısı üçün söhbətdə təsdiqlədiyiniz ünvanı daxil edin.

```bash
read -r -p 'Mövcud .env.stage10 tam yolu: ' provider_source
python3 scripts/prepare_provider_env.py "$provider_source" "$STAGE_ENV_FILE"
bash scripts/start-provider-staging.sh
stage=(docker compose --env-file "$STAGE_ENV_FILE" -p cvats-provider-staging -f scripts/provider-staging.yml)
"${stage[@]}" ps
"${stage[@]}" cp caddy:/data/caddy/pki/authorities/local/root.crt "$HOME/cvats-staging-ca.crt"
sha256sum "$HOME/cvats-staging-ca.crt"
curl --cacert "$HOME/cvats-staging-ca.crt" --resolve "$STAGE_DOMAIN:18443:127.0.0.1" "https://$STAGE_DOMAIN:18443/healthz"
```

Eyni mərhələni təkrar açanda yeni parol və env yaratmayın. Mövcud private env və eyni layihə adını saxlayın. Caddy CA-nın yalnız public sertifikatını götürün. DNS adı hesabınızda hələ qeydiyyatdan keçməyib. Domeni OAuth tətbiqinə əlavə etməzdən əvvəl ona nəzarəti əldə edin və provayder tələb edərsə təsdiqləyin. Staging üçün serverin 18443 portunu internetə açmaq lazım deyil.

## 2. Məhdud SSH tuneli

Sadəcə sahibin öz staging yoxlaması üçün hazırkı SSH hesabı istifadə edilə bilər. Başqasına giriş veriləcəksə, Windows test operatoru müvəqqəti açar cütü yaradır və yalnız .pub faylını server sahibinə verir.

```powershell
ssh-keygen -t ed25519 -f "$HOME\.ssh\cvats-stage-tunnel" -C cvats-stage-test
```

Aşağıdakı host səviyyəli dəyişikliklər yalnız ayrıca sahib təsdiqindən sonra edilir. Mövcud SSH sessiyasını yoxlama bitənədək açıq saxlayın. cvats-tunnel adlı yeni, qrup üzvlüyü olmayan hesab tələb olunur. Aşağıdakı fayl yoluna operatorun yoxlanılmış public key-i yerləşdirilməlidir. Bu hesab shell, SFTP, sudo və Docker socket əldə etmir. Əvvəlki istifadəçini bu məqsədlə dəyişməyin.

```bash
sudo useradd -m -s /usr/sbin/nologin cvats-tunnel
sudo install -d -m 700 -o cvats-tunnel -g cvats-tunnel /home/cvats-tunnel/.ssh
sudo install -m 600 -o cvats-tunnel -g cvats-tunnel "$HOME/cvats-stage-tunnel.pub" /home/cvats-tunnel/.ssh/authorized_keys
sudo install -m 644 scripts/staging-ssh-match.conf.example /etc/ssh/sshd_config.d/65-cvats-stage.conf
sudo /usr/sbin/sshd -t
sudo /usr/sbin/sshd -T -C user=cvats-tunnel,host=localhost,addr=127.0.0.1 | grep -E 'maxsessions|allowtcpforwarding|permitopen|allowstreamlocalforwarding|authenticationmethods'
# MaxSessions 0, AllowTcpForwarding local və PermitOpen 127.0.0.1:18443 təsdiqləndikdən sonra:
sudo systemctl reload ssh
id cvats-tunnel
```

İstifadə müddəti bitdikdə sahib authorized_keys faylını kənara çəkir və həmin istifadəçinin mövcud SSH sessiyalarını bağlayır. Audit üçün `sudo journalctl -u ssh` istifadə olunur. Uğurlu SSH girişi və açar fingerprint-i izlənə bilər. ATS əməliyyatları ayrıca tətbiq tarixçəsindədir. Operatorun Docker və məxfi faylları oxuması üçün əlavə qrup və ACL verilməməlidir.

Windows-da ayrıca Firefox test profili yaradın. Public CA sertifikatını sahibin təsdiqlənmiş SSH bağlantısından götürün, SHA-256-nı serverdəki ilə müqayisə edin və yalnız test profilinin Authorities bölməsinə import edin. İş bitdikdə profili silin. Bu sertifikatı Windows-un ümumi Trusted Root anbarına əlavə etməyə ehtiyac yoxdur. Windows hosts faylına (administrator redaktəsi) yalnız staging adı üçün `127.0.0.1 cvats-staging-esmira.duckdns.org` sətrini əlavə edin.

```powershell
scp -i "$HOME\Downloads\<ssh-acariniz>.key" ubuntu@<SERVER_IP>:~/cvats-staging-ca.crt "$HOME\Downloads\cvats-staging-ca.crt"
Get-FileHash "$HOME\Downloads\cvats-staging-ca.crt" -Algorithm SHA256
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18443:127.0.0.1:18443 -i "$HOME\.ssh\cvats-stage-tunnel" cvats-tunnel@<SERVER_IP>
```

Profil həmin tuneldən https://cvats-staging-esmira.duckdns.org:18443 ünvanını açır. Bu HTTPS sxemi brauzer yönləndirməsi üçün nəzərdə tutulub. Provayder domen mülkiyyətini, istifadəçi consent-ini və redirect URI-ni öz qaydalarına görə yoxlayır. Public webhook və ya internetdən fasiləsiz monitorinq bu tunelə çata bilməz.

## 3. Hesablar, geri dönüş ünvanları və məktublar

| Portal | Serverdə parametrlər | Web redirect URI |
|---|---|---|
| Google Cloud Console, OAuth web client, Google Calendar API | GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET | https://cvats-staging-esmira.duckdns.org:18443/api/calendar/callback/google |
| Microsoft Entra, App registration, Web platform | MS_CLIENT_ID, MS_CLIENT_SECRET, MS_TENANT | https://cvats-staging-esmira.duckdns.org:18443/api/calendar/callback/microsoft |

Ayrıca test hesablarının primary/default təqvimindən istifadə edin. Google calendar.events, openid, email və offline access tələb olunur. Graph üçün delegated Calendars.ReadWrite, User.Read və offline_access tələb olunur. Təqvim və login SSO ayrı tətbiq axınlarıdır. HR test hesabı staging admin tərəfindən yaradılır, ünvanı yeganə icazəli test alıcısı olur. HR öz hesabında “Hesabım” üzərindən Google və Outlook-a icazə verir. Staging hesablarını real namizədlərlə doldurmayın.

```bash
# Hər provayder üçün --test-calendar-account tam olaraq qoşulan test hesabının emailidir.
read -r -p 'Google test təqvim hesabı: ' google_test
"${stage[@]}" exec -T app python scripts/calendar_probe.py google --hr HR --test-calendar-account "$google_test"
read -r -p 'Microsoft test təqvim hesabı: ' ms_test
"${stage[@]}" exec -T app python scripts/calendar_probe.py microsoft --hr HR --test-calendar-account "$ms_test"
# Tam axın (R3): təklif → namizəd təsdiqi → hadisə → yeni vaxt (köhnə hadisə silinir, yenisi yaranır) → HR ləğvi → təmizlik
"${stage[@]}" exec -T app python scripts/calendar_flow_probe.py google --hr HR --test-calendar-account "$google_test"
"${stage[@]}" exec -T app python scripts/calendar_flow_probe.py microsoft --hr HR --test-calendar-account "$ms_test"
```

Hər iki skript yalnız `ATS_PROVIDER_STAGING=1` olan staging-də işləyir və HR-ın qoşduğu hesab `--test-calendar-account` ilə eyni olmalıdır. Uğurlu nəticə: `CAL_FLOW=PASSED provider=...`. Uğursuz olduqda hansı addımda dayandığı (`step=`) göstərilir və yaradılan test hadisələri silinməyə çalışılır.

Məktubların mövzusu SMTP səviyyəsində [ATS TEST] ilə başlayır. Başqa alıcı bloklanır. Sintetik namizəd və HR test bildirişləri üçün təsdiqlənmiş ünvanı istifadə edin. Interview və Rejected AZ/EN, HR təsdiq/imtina, Offer qəbul/imtina və təkrar klik yoxlanmalıdır. Qutuda görünən mövzuları və sayları qeyd edin. Tokenli linkləri və tam məktubları paylaşmayın. SMTP-nin məktubu qəbul etməsi ilə inbox çatdırılması ayrı ölçülür.

## 4. Xərclər və monitorinq

İlkin staging faylında ATS_TEST_SPEND_APPROVED=0. Təsdiqdən əvvəl real Gemini/Azure sorğusu bloklanır. Büdcə hər provayder üçün 5 USD-dir. Azure regionu və Read tarifini, Gemini model ID-sini, həmin modelin input və thinking daxil çıxış token tarifini və sənədləşdirilmiş maksimum token saylarını təsdiqləyin. Private env faylına ATS_TEST_PRICED_MODEL, ATS_TEST_MAX_INPUT_TOKENS, ATS_TEST_MAX_OUTPUT_TOKENS, AI_INPUT_COST_PER_MILLION_USD, AI_OUTPUT_COST_PER_MILLION_USD və AI_AZURE_OCR_COST_PER_1000_PAGES_USD yazılır. Sonra yalnız sahib təsdiqi ilə ATS_TEST_SPEND_APPROVED=1 edilir və staging compose yenilənir. Büdcə hər cəhddən əvvəl ən yüksək mümkün model xərcini rezerv edir. Uğursuz çağırış rezervi geri qaytarılmır. Ledger ayrıca volume-da qalmalıdır. Bu hədd test layihəsinin çağırışlarını əhatə edir. Eyni provayder açarının başqa tətbiqlərdə istifadəsi ayrıca hesablanır. Embeddings üçün ayrıca tarif və razılıq təsdiqlənənədək bu staging büdcəsi icazə vermir.

```bash
# Təsdiqdən sonra tək addımdan başlayın. Nəticəni və provider kvotasını görüb 5, 10, 25, 50-yə keçin.
"${stage[@]}" exec -T app python scripts/staging-ai-probe.py gemini 1
"${stage[@]}" exec -T app python scripts/staging-ai-probe.py azure 1
```

Hər Azure çağırışı bir sintetik səhifə ilə məhdudlaşır. Gemini üçün dəyişən latest alias yerinə qiymətləndirilmiş model ID tələb olunur. Büdcə tükənərsə sınağın müvafiq pilləsi dayandırılır. Sentry üçün staging layihəsinin DSN-ni STAGE_SENTRY_DSN olaraq ayrıca saxlayın və test xətasının gəldiyini, şəxsi məlumatların görünmədiyini, növbə/backup/disk alertinin məsul şəxsə çatdığını yoxlayın. OCI production volume və açarlarını staging-ə bağlamayın.
