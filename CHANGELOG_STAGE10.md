# Stage 10 — Dəyişikliklər

## 10.1 Offer/Rejected email: səbəb artıq gizlənmir, dublikat qorunması
**Nəyi düzəldir.** Əvvəl Offer məktubu getməyəndə sistem yalnız "failed/skipped" deyirdi, real səbəb itirdi (daxili xəta isə səssizcə udulurdu). Üstəlik uğursuz Offer-i yenidən göndərmək üçün yol yox idi (namizəd artıq Offer mərhələsindədir, mərhələ "dəyişmir").
- Real səbəb indi toast-da, namizəd tarixçəsində ("Offer məktubu GÖNDƏRİLMƏDİ: ...") və `outbox.error`-da saxlanır (parol/token maskalanır).
- **Email diaqnostika** düyməsi (admin): DNS → bağlantı → TLS → login addımlarını yoxlayır, istəsəniz sınaq məktubu göndərir, son uğursuz məktubları siyahılayır.
- **"Offer / Rejected məktubunu yenidən göndər"** düyməsi (namizəd → Email tabı). Offer üçün yeni link yaranır, köhnə ləğv olunur. Cavab müddəti keçibsə yeni tarix soruşulur.
- 24 saatlıq limit yalnız həqiqətən göndərilmiş məktubları sayır (əvvəl ilişib qalmış `sending` sətirləri limiti şişirdirdi).
- Daxili xətalar artıq logda (`logging.exception`) görünür.

**Dublikat riski (SMTP / Calendar).**
- Email: at-most-once. Proses göndəriş zamanı ölübsə, sətir 10 dəqiqədən sonra `uncertain` ("çatıb-çatmadığı məlum deyil") olur və **avtomatik təkrar göndərilmir**; HR qərar verir. Hər məktubun `Message-ID`-si sabitdir.
- Google Calendar: sabit hadisə ID-si; təkrar cəhd 409 alırsa mövcud hadisə götürülür (silinmişdirsə bərpa olunur). Outlook: `transactionId`.
- Retry növbəsində məktub mətni (içində birdəfəlik link) bazada **şifrəli** saxlanır.

Testlər: 11 + 1 yeni (cəmi 232).

## Stage 10.2 — account deletion
- Admin-only DELETE /api/users/{uid}; self-deletion prohibited. Account and authentication artifacts removed transactionally; candidate records, historical scores and audit attribution retained.
- Pending assigned approvals cancelled. Deletion blocked while open/booked interviews, recorded external calendar events or unexpired pending offers remain; resolve these before deletion. External provider tokens are removed locally, not revoked remotely.
- Admin UI confirmation and delete button. Existing session revocation remains separate.
- Targeted account deletion test passed; Node syntax checks passed for all 12 static HTML pages. Full regression timed out; browser and live integrations not verified.
