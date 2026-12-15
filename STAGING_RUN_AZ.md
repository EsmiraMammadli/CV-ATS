# Stage 10 — vahid staging yoxlaması

Production qovluğunda deyil, ayrıca açılmış release qovluğunda işlədin. Docker Compose v2, Python 3 və internet (image və brauzer paketləri üçün) tələb olunur. Port 18080 boş olmalıdır.

```bash
bash scripts/staging_verify.sh
```

Skript təsadüfi test parolları, unikal Compose layihəsi və ayrıca volume yaradır. Production `.env` istifadə edilmir. PostgreSQL migration, paralel yazma/oxuma, regressiya, HTTP yükü, app restart və admin/HR brauzer yoxlamaları icra olunur. Xəta olarsa dayanır; test konteynerləri və volume-lar silinir. Brauzer asılılıqları yalnız müvəqqəti konteynerə quraşdırılır.

Bu skript real SMTP/OAuth, xarici backup, AI yükü, penetrasiya auditi və production rollback sertifikasiyası deyil. Bu yoxlamalar ayrıca faktiki mühitdə aparılmalıdır. PostgreSQL-ə production keçidi tələb olunmur; SQLite saxlanıla bilər.
