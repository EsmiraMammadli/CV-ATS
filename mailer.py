"""Email göndərişi: SMTP, şablonlar və outbox (göndəriş tarixçəsi).

Qayda:
- Sistem yalnız "müraciətiniz alındı" kimi texniki məktubları özü göndərir.
- Dəvət, rədd, təklif: əvvəl qaralama yaranır, HR mətni görüb "Təsdiqlə və göndər" basanda gedir.
- Bir ünvana sutka ərzində göndərilən avtomatik məktub sayı məhdudlaşdırılıb (spam-a çevrilməsin).
"""
import os
import re
import smtplib
import ssl

import db


class MailError(Exception):
    pass


class Outcome(str):
    """'sent' | 'skipped' | 'limited' | 'failed' kimi adi sətir kimi davranır, amma `.detail` real səbəbi daşıyır."""
    detail = ""

    def __new__(cls, status: str, detail: str = ""):
        o = super().__new__(cls, status)
        o.detail = detail
        return o


SKIP_REASONS = {
    "no_smtp": "SMTP qurulmayıb (.env-də SMTP_HOST və MAIL_FROM yoxdur)",
    "bad_email": "Namizədin email ünvanı yoxdur və ya yanlışdır",
}


def _env(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def configured() -> bool:
    return bool(_env("SMTP_HOST") and _env("MAIL_FROM"))


def company() -> str:
    return _env("COMPANY_NAME") or "Şirkət"


def base_url() -> str:
    return _env("PUBLIC_BASE_URL").rstrip("/")


def status() -> dict:
    return {"configured": configured(), "from": _env("MAIL_FROM"), "company": company(), "auto_ack": auto_ack_enabled()}


def auto_ack_enabled() -> bool:
    return _env("AUTO_ACK", "1") != "0"


_CTRL = re.compile(r"[\x00-\x1f\x7f]")
EMAIL_RE = re.compile(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]{2,}")


def clean_line(s, limit: int = 200) -> str:
    """Bir sətirlik sahə: idarəedici simvollar (CR/LF daxil) çıxarılır, başlıq inyeksiyası olmasın."""
    return _CTRL.sub(" ", str(s or "")).strip()[:limit]


def valid_email(addr: str) -> bool:
    return bool(addr) and bool(EMAIL_RE.fullmatch(addr.strip()))


# ---------------------------------------------------------------- SMTP
class DeliveryUncertain(MailError):
    """The connection closed before the final delivery acknowledgement."""


def failure_status(error):
    return "uncertain" if isinstance(error, DeliveryUncertain) else "failed"


def _safe_error(e) -> str:
    """Real xəta mətni (parol/açar sızmasın deyə qısaldılır və həssas dəyərlər maskalanır)."""
    t = clean_line(str(e), 300)
    t = re.sub(r"[A-Za-z0-9_-]{20,}", "***", t)  # token/link kimi uzun açarlar xəta mətninə düşməsin
    for key in ("SMTP_PASSWORD", "SMTP_USER"):
        v = os.getenv(key)
        if v and len(v) > 3:
            t = t.replace(v, "***")
    return t


def _enqueue_retry(c, mid: int, body: str) -> None:
    import durable
    durable.enqueue(c, f"email:{mid}", "email", {"mid": mid, "body": body}, 60)


import contextlib
import contextvars

_MSGKEY: contextvars.ContextVar[str] = contextvars.ContextVar("msgkey", default="")


@contextlib.contextmanager
def msgkey(key: str):
    """Bu blokdakı send_smtp çağırışı sabit Message-ID alır (təkrar göndərişdə qəbul edən eyni ID-ni görür)."""
    tok = _MSGKEY.set(key)
    try:
        yield
    finally:
        _MSGKEY.reset(tok)


def send_smtp(to: str, subject: str, body: str, key: str = "") -> None:
    key = key or _MSGKEY.get()
    from email.headerregistry import Address
    from email.message import EmailMessage
    from email.utils import formatdate, make_msgid

    if not configured():
        raise MailError("SMTP qurulmayıb (.env-də SMTP_HOST və MAIL_FROM yazın)")
    to = clean_line(to)
    if not valid_email(to):
        raise MailError("Email ünvanı yanlışdır")
    if _env("ATS_PROVIDER_STAGING") == "1":
        allowed = _env("ATS_TEST_RECIPIENT")
        if not valid_email(allowed) or to.casefold() != allowed.casefold():
            raise MailError("Staging göndərişi yalnız təsdiqlənmiş test alıcısına icazəlidir")
        subject = "[ATS TEST] " + subject
    sender = _env("MAIL_FROM")
    try:
        user, _, domain = sender.partition("@")
        from_hdr = Address(display_name=clean_line(_env("MAIL_FROM_NAME") or company(), 80), username=user, domain=domain)
    except Exception as e:  # noqa: BLE001
        raise MailError(f"MAIL_FROM yanlışdır: {e}") from e

    msg = EmailMessage()
    msg["Subject"] = clean_line(subject)
    msg["From"] = from_hdr
    msg["To"] = to
    if _env("MAIL_REPLY_TO"):
        msg["Reply-To"] = clean_line(_env("MAIL_REPLY_TO"))
    msg["Date"] = formatdate(localtime=False)
    if key:
        import hashlib
        msg["Message-ID"] = f"<ats-{hashlib.sha256(key.encode()).hexdigest()[:24]}@{domain or 'localhost'}>"
    else:
        msg["Message-ID"] = make_msgid(domain=domain or None)
    msg.set_content(body)

    host = _env("SMTP_HOST")
    port = int(_env("SMTP_PORT", "587") or 587)
    security = _env("SMTP_SECURITY", "starttls").lower()  # starttls | ssl | none
    ctx = ssl.create_default_context()
    if security not in {"ssl", "starttls", "none"}:
        raise MailError("SMTP_SECURITY dəyəri yanlışdır")
    accepted = False
    try:
        server = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx) if security == "ssl" else smtplib.SMTP(host, port, timeout=20)
        with server:
            if security == "starttls":
                server.starttls(context=ctx)
            if _env("SMTP_USER"):
                server.login(_env("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
            try:
                server.send_message(msg)
            except smtplib.SMTPResponseException:
                raise
            except (smtplib.SMTPServerDisconnected, TimeoutError, ConnectionError, OSError) as exc:
                if isinstance(exc, smtplib.SMTPException) and not isinstance(exc, smtplib.SMTPServerDisconnected):
                    raise
                raise DeliveryUncertain("SMTP göndərişinin nəticəsi təsdiqlənmədi") from exc
            accepted = True
    except (smtplib.SMTPException, OSError) as e:
        if accepted:  # QUIT failed after server accepted the message
            return
        raise MailError(f"Göndərmək alınmadı: {str(e)[:200]}") from e


# ---------------------------------------------------------------- şablonlar
_SIGN_AZ = "Hörmətlə,\n{company} HR komandası"
_SIGN_EN = "Best regards,\n{company} HR team"

TEMPLATES = {
    "ack": {
        "az": (
            "{vacancy}: müraciətiniz alındı",
            "Salam {name},\n\n\"{vacancy}\" vakansiyası üzrə müraciətiniz qəbul olundu. Təşəkkür edirik.\n"
            "CV-niz HR mütəxəssisi tərəfindən nəzərdən keçiriləcək. Qərarı insan verir; sistem yalnız ilkin analizdə kömək edir.\n\n"
            "Bu müraciəti siz etməmisinizsə, bu məktuba məhəl qoymayın.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: we received your application",
            "Hello {name},\n\nWe have received your application for \"{vacancy}\". Thank you.\n"
            "A member of our HR team will review your CV. Decisions are made by people; the system only assists with the first review.\n\n"
            "If you did not apply, please ignore this message.\n\n" + _SIGN_EN,
        ),
    },
    "invite": {
        "az": (
            "{vacancy}: müsahibəyə dəvət",
            "Salam {name},\n\n\"{vacancy}\" vakansiyasına göstərdiyiniz maraq üçün təşəkkür edirik. CV-nizi nəzərdən keçirdik və sizi müsahibəyə dəvət etmək istəyirik.\n\n"
            "{time_block}Uyğun olduğunuz günləri və saatları bizə bildirin, müsahibə vaxtını sizinlə razılaşdıraq.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: interview invitation",
            "Hello {name},\n\nThank you for your interest in \"{vacancy}\". We reviewed your CV and would like to invite you to an interview.\n\n"
            "{time_block}Please let us know which days and times suit you and we will arrange the interview.\n\n" + _SIGN_EN,
        ),
    },
    "reject": {
        "az": (
            "{vacancy}: müraciətiniz barədə",
            "Salam {name},\n\n\"{vacancy}\" vakansiyasına müraciət etdiyiniz üçün təşəkkür edirik. Müraciətiniz diqqətlə nəzərdən keçirildi. "
            "Bu dəfə başqa namizədlərlə davam etmək qərarına gəldik.\n\n"
            "Sizə uğurlar arzulayırıq.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: update on your application",
            "Hello {name},\n\nThank you for applying for \"{vacancy}\". Your application was carefully reviewed. "
            "We have decided to continue with other candidates this time.\n\nWe wish you every success.\n\n" + _SIGN_EN,
        ),
    },
    "offer": {
        "az": (
            "{vacancy}: iş təklifi",
            "Salam {name},\n\nMüsahibə proseslərinin nəticəsində sizə \"{vacancy}\" vəzifəsi üzrə iş təklifi göndərməkdən məmnunuq.\n\n"
            "Şərtlər (maaş, başlama tarixi, iş rejimi): [doldurun]\n\nCavabınızı [tarix]-dək gözləyirik.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: job offer",
            "Hello {name},\n\nFollowing the interview process, we are pleased to offer you the \"{vacancy}\" position.\n\n"
            "Terms (salary, start date, work arrangement): [fill in]\n\nWe look forward to your reply by [date].\n\n" + _SIGN_EN,
        ),
    },
    "talent_invite": {
        "az": (
            "{company}: gələcək vakansiyalar üçün CV-nizi saxlayaq?",
            "Salam {name},\n\n\"{vacancy}\" vakansiyası üzrə müraciətiniz üçün təşəkkür edirik.\n"
            "İstəsəniz, CV-nizi gələcəkdə açılacaq uyğun vakansiyalar üçün də saxlaya bilərik. Bu, ancaq sizin razılığınızla olur "
            "və istədiyiniz vaxt geri götürə bilərsiniz.\n\nRazılıq vermək üçün: {link}\n\n"
            "Razılıq vermirsinizsə, heç nə etməyin: məlumatlarınız adi saxlama müddəti bitəndə silinəcək.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company}: may we keep your CV for future roles?",
            "Hello {name},\n\nThank you for applying for \"{vacancy}\".\nWith your permission we can also keep your CV for suitable future openings. "
            "This only happens with your consent and you can withdraw it at any time.\n\nTo give consent: {link}\n\n"
            "If you do not agree, do nothing: your data will be deleted when the normal retention period ends.\n\n" + _SIGN_EN,
        ),
    },
    "erasure_confirm": {
        "az": (
            "{company}: məlumatların silinməsi tələbinin təsdiqi",
            "Salam,\n\nSizin email ünvanınızla məlumatların {action_az} tələbi göndərilib.\n"
            "Tələbi təsdiqləmək üçün keçidə daxil olun (24 saat etibarlıdır): {link}\n\n"
            "Bu tələbi siz göndərməmisinizsə, bu məktuba məhəl qoymayın. Heç nə silinməyəcək.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company}: confirm your data request",
            "Hello,\n\nA request to {action_en} was submitted for this email address.\n"
            "To confirm it, open this link (valid for 24 hours): {link}\n\n"
            "If you did not make this request, ignore this message. Nothing will be deleted.\n\n" + _SIGN_EN,
        ),
    },
    "password_reset": {
        "az": (
            "{company} ATS: parolun sıfırlanması",
            "Salam {name},\n\nParolu sıfırlamaq üçün keçidə daxil olun (1 saat etibarlıdır): {link}\n\n"
            "Bu tələbi siz göndərməmisinizsə, bu məktuba məhəl qoymayın. Parolunuz dəyişməyəcək.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: password reset",
            "Hello {name},\n\nTo reset your password open this link (valid for 1 hour): {link}\n\n"
            "If you did not request this, ignore this message. Your password stays the same.\n\n" + _SIGN_EN,
        ),
    },
    "verify_account": {
        "az": (
            "{company} ATS: hesabınızı təsdiqləyin",
            "Salam {name},\n\nSizin üçün {company} ATS sistemində hesab yaradılıb (istifadəçi adı: {username}).\n"
            "Hesabı təsdiqləmək və öz parolunuzu təyin etmək üçün keçidə daxil olun (48 saat etibarlıdır): {link}\n\n"
            "Təsdiqdən əvvəl sistemə daxil olmaq mümkün deyil. Bu hesabı gözləmirdinizsə, məktuba məhəl qoymayın.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: verify your account",
            "Hello {name},\n\nAn account was created for you (username: {username}).\n"
            "Open this link to verify it and choose your own password (valid for 48 hours): {link}\n\n"
            "You cannot sign in before verifying. If you did not expect this, ignore this message.\n\n" + _SIGN_EN,
        ),
    },
    "verify_registration": {
        "az": (
            "{company} ATS: qeydiyyatı təsdiqləyin",
            "Salam {name},\n\n{company} ATS sistemində \"{username}\" istifadəçi adı ilə qeydiyyat sorğusu verildi.\n"
            "Emailinizi təsdiqləmək üçün keçidə daxil olun (48 saat etibarlıdır): {link}\n\n"
            "Bundan sonra sorğunuz adminə gedəcək. Hesab admin təsdiqləyənə qədər sistemə giriş olmayacaq.\n"
            "Bu sorğunu siz vermədinizsə, məktuba məhəl qoymayın: heç bir hesab yaranmayacaq.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: confirm your registration",
            "Hello {name},\n\nA registration request was made on {company} ATS with the username \"{username}\".\n"
            "Open this link to confirm your email (valid for 48 hours): {link}\n\n"
            "After that your request goes to an admin. You cannot sign in until the admin approves it.\n"
            "If you did not make this request, ignore this message: no account will be created.\n\n" + _SIGN_EN,
        ),
    },
    "new_registration": {
        "az": (
            "{company} ATS: yeni qeydiyyat sorğusu ({username})",
            "Salam {name},\n\nYeni istifadəçi qeydiyyat sorğusu verdi və emailini təsdiqlədi.\nAd: {applicant}\nİstifadəçi adı: {username}\nEmail: {email}\n\n"
            "Baxmaq və rol verib təsdiqləmək (və ya rədd etmək) üçün sistemə daxil olun, \"İstifadəçilər\" bölməsi: {link}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: new registration request ({username})",
            "Hello {name},\n\nA new user requested an account and confirmed their email.\nName: {applicant}\nUsername: {username}\nEmail: {email}\n\n"
            "Sign in and open Users to review, choose a role and approve (or reject): {link}\n\n" + _SIGN_EN,
        ),
    },
    "registration_approved": {
        "az": (
            "{company} ATS: hesabınız təsdiqləndi",
            "Salam {name},\n\n\"{username}\" hesabınız admin tərəfindən təsdiqləndi. Rolunuz: {role}.\nİndi öz parolunuzla daxil ola bilərsiniz: {link}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: your account was approved",
            "Hello {name},\n\nYour account \"{username}\" was approved by an admin. Role: {role}.\nYou can now sign in with your password: {link}\n\n" + _SIGN_EN,
        ),
    },
    "registration_rejected": {
        "az": (
            "{company} ATS: qeydiyyat sorğusu",
            "Salam {name},\n\n\"{username}\" üçün qeydiyyat sorğunuz təsdiqlənmədi.\nSual varsa, şirkətin HR komandası ilə əlaqə saxlayın.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: registration request",
            "Hello {name},\n\nYour registration request for \"{username}\" was not approved.\nIf you have questions, contact the HR team.\n\n" + _SIGN_EN,
        ),
    },
    "confirm_action": {
        "az": (
            "{company} ATS: {action_az} təsdiqi",
            "Salam {name},\n\nHesabınızda {action_az} tələbi verildi.\nTəsdiqləmək üçün keçidə daxil olun (1 saat etibarlıdır): {link}\n\n"
            "Bu tələbi siz vermədinizsə, məktuba məhəl qoymayın: heç nə dəyişməyəcək. Parolunuzu dəyişməyi məsləhət görürük.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: confirm {action_en}",
            "Hello {name},\n\nA request to {action_en} was made on your account.\nOpen this link to confirm (valid for 1 hour): {link}\n\n"
            "If you did not request this, ignore this message: nothing will change.\n\n" + _SIGN_EN,
        ),
    },
    "account_changed": {
        "az": (
            "{company} ATS: hesabınızda dəyişiklik",
            "Salam {name},\n\nHesabınızda dəyişiklik edildi: {action_az}.\nBunu siz etməmisinizsə, dərhal adminə müraciət edin.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: your account was changed",
            "Hello {name},\n\nYour account was changed: {action_en}.\nIf this was not you, contact an admin immediately.\n\n" + _SIGN_EN,
        ),
    },
    "new_device": {
        "az": (
            "{company} ATS: yeni cihazdan giriş",
            "Salam {name},\n\nHesabınıza yeni cihazdan daxil olundu.\nVaxt: {when}\nCihaz: {device}\nIP: {ip}\n\n"
            "Bu siz idinizsə, heç nə etmək lazım deyil. Siz deyildinizsə, dərhal parolunuzu dəyişin və \"Hesabım\" bölməsindən bütün sessiyaları bağlayın.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: sign-in from a new device",
            "Hello {name},\n\nYour account was signed in from a new device.\nTime: {when}\nDevice: {device}\nIP: {ip}\n\n"
            "If this was you, no action is needed. If not, change your password now and sign out all sessions in My account.\n\n" + _SIGN_EN,
        ),
    },
    "lockout_alert": {
        "az": (
            "{company} ATS: hesab kilidləndi ({username})",
            "Salam {name},\n\n\"{username}\" hesabı çoxlu uğursuz giriş cəhdinə görə {minutes} dəqiqəlik kilidləndi.\nVaxt: {when}\nSon cəhdin IP ünvanı: {ip}\n\n"
            "Bu hesab sahibinin özü ola bilər (parolu unudub). Şübhəli görünürsə, fəaliyyət jurnalına baxın.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: account locked ({username})",
            "Hello {name},\n\nAccount \"{username}\" was locked for {minutes} minutes after repeated failed sign-ins.\nTime: {when}\nLast attempt IP: {ip}\n\n" + _SIGN_EN,
        ),
    },
    "status_update": {
        "az": (
            "{vacancy}: müraciətinizin statusu",
            "Salam {name},\n\n\"{vacancy}\" vakansiyası üzrə müraciətiniz barədə yenilik var: {stage_text}.\n"
            "Müraciətinizin cari vəziyyətini istənilən vaxt buradan izləyə bilərsiniz: {link}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: update on your application",
            "Hello {name},\n\nThere is an update on your application for \"{vacancy}\": {stage_text}.\n"
            "You can follow its current status here at any time: {link}\n\n" + _SIGN_EN,
        ),
    },
    "approval_request": {
        "az": (
            "{company} ATS: təsdiqiniz gözlənilir ({vacancy})",
            "Salam {name},\n\n{requester} sizdən \"{vacancy}\" vakansiyası üzrə namizəd ({candidate}) barədə təsdiq istəyir: {kind}.\n{note}"
            "Baxmaq və qərar vermək üçün sistemə daxil olun: {link}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: approval requested ({vacancy})",
            "Hello {name},\n\n{requester} is asking for your approval on a candidate ({candidate}) for \"{vacancy}\": {kind}.\n{note}"
            "Sign in to review and decide: {link}\n\n" + _SIGN_EN,
        ),
    },
    "approval_result": {
        "az": (
            "{company} ATS: təsdiq qərarı ({vacancy})",
            "Salam {name},\n\n{decider} \"{vacancy}\" üzrə {candidate} barədə sorğunuza cavab verdi: {decision}.\n{note}\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: approval decision ({vacancy})",
            "Hello {name},\n\n{decider} answered your request about {candidate} for \"{vacancy}\": {decision}.\n{note}\n" + _SIGN_EN,
        ),
    },
    "slot_booked": {
        "az": (
            "{company} ATS: namizəd müsahibə vaxtı seçdi",
            "Salam {name},\n\n\"{vacancy}\" üzrə {candidate} müsahibə vaxtı seçdi: {when}.\nYer/link: {location}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: candidate picked an interview time",
            "Hello {name},\n\n{candidate} picked an interview time for \"{vacancy}\": {when}.\nPlace/link: {location}\n\n" + _SIGN_EN,
        ),
    },
    "slot_declined": {
        "az": (
            "{company} ATS: namizəd müsahibə vaxtını qəbul etmədi",
            "Salam {name},\n\n{candidate} \"{vacancy}\" üzrə təklif olunan müsahibə vaxtının uyğun olmadığını bildirdi: {when}.\n{request}{note}Yeni (son) vaxt təklif etmək üçün ATS-də namizədin \"Vaxt və status\" tabını açın.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: candidate declined the interview time",
            "Hello {name},\n\n{candidate} cannot attend the proposed interview time for \"{vacancy}\": {when}.\n{request}{note}Open the candidate's \"Time and status\" tab in ATS to propose the final time.\n\n" + _SIGN_EN,
        ),
    },
    "offer_response_accepted": {
        "az": (
            "{company}: namizəd iş təklifini qəbul etdi",
            "Salam {name},\n\n{candidate} \"{vacancy}\" vakansiyası üzrə iş təklifini qəbul etdi.\nTarix/saat: {when}\nÜnvan: {location}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company}: candidate accepted the job offer",
            "Hello {name},\n\n{candidate} accepted the job offer for \"{vacancy}\".\nDate/time: {when}\nLocation: {location}\n\n" + _SIGN_EN,
        ),
    },
    "offer_response_declined": {
        "az": (
            "{company}: namizəd iş təklifindən imtina etdi",
            "Salam {name},\n\n{candidate} \"{vacancy}\" vakansiyası üzrə iş təklifindən imtina etdi.\nTarix/saat: {when}\nÜnvan: {location}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company}: candidate declined the job offer",
            "Hello {name},\n\n{candidate} declined the job offer for \"{vacancy}\".\nDate/time: {when}\nLocation: {location}\n\n" + _SIGN_EN,
        ),
    },
    "portal_activity": {
        "az": (
            "{company} ATS: namizəd portal vasitəsilə {what_short}",
            "Salam {name},\n\n{candidate} \"{vacancy}\" vakansiyası üzrə namizəd portalı vasitəsilə {what}.\n{detail}\n"
            "Baxmaq üçün ATS-də namizədin adına klikləyin və \"Əlavə sənədlər\" tabını açın: {link}\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: candidate {what_short} via the portal",
            "Hello {name},\n\n{candidate} ({vacancy}) {what} via the candidate portal.\n{detail}\n"
            "Open the candidate in ATS and go to the \"Additional documents\" tab: {link}\n\n" + _SIGN_EN,
        ),
    },
    "interview_unavailable": {
        "az": (
            "{vacancy}: seçdiyiniz müsahibə vaxtı",
            "Salam {name},\n\nTəəssüf ki, seçdiyiniz vaxt ({when}) HR komandasının cədvəlində boş deyil. "
            "Qeyd etdiyiniz boş vaxtlarınızı nəzərə alaraq sizə yaxın zamanda yeni müsahibə vaxtı təklif edəcəyik.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: your requested interview time",
            "Hello {name},\n\nUnfortunately, the time you requested ({when}) is not available in our HR team's schedule. "
            "We will propose a new interview time shortly, taking the availability you shared into account.\n\n" + _SIGN_EN,
        ),
    },
    "interview_no_overlap": {
        "az": (
            "{vacancy}: müsahibə vaxtı uyğun gəlmədi",
            "Salam {name},\n\nQeyd etdiyiniz boş vaxtlar ({availability}) HR komandasının müsahibə cədvəli ilə üst-üstə düşmədi və bu səbəbdən müsahibəni planlaşdıra bilmədik. "
            "Təəssüf ki, bu səbəbdən müraciətiniz bu vakansiya üzrə davam etdirilmir. Göstərdiyiniz maraq üçün təşəkkür edirik.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: interview time did not match",
            "Hello {name},\n\nThe availability you shared ({availability}) does not overlap with our HR team's interview schedule, so we could not book an interview. "
            "Unfortunately, your application for this position will therefore not move forward. Thank you for your interest.\n\n" + _SIGN_EN,
        ),
    },
    "interview_calendar_deleted": {
        "az": (
            "{company} ATS: müsahibə təqvimdən silindiyi üçün ləğv edildi",
            "Salam {name},\n\n\"{vacancy}\" üzrə {candidate} ilə {when} tarixli müsahibənin hadisəsi təqvimdən əl ilə silinib. "
            "Sistem müsahibəni \"Ləğv edilib\" kimi qeyd etdi. Namizədə avtomatik məktub GÖNDƏRİLMƏYİB.\n"
            "Səhvən silinibsə, namizədə yenidən vaxt təklif edin; bilərəkdən silinibsə, namizədə ləğv barədə məlumat verin.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: interview cancelled because its calendar event was deleted",
            "Hello {name},\n\nThe calendar event of the interview with {candidate} for \"{vacancy}\" on {when} was deleted manually. "
            "The interview is now marked as cancelled. The candidate has NOT been emailed automatically.\n\n" + _SIGN_EN,
        ),
    },
    "slot_auto_booked": {
        "az": (
            "{company} ATS: müsahibə avtomatik yerləşdirildi",
            "Salam {name},\n\n\"{vacancy}\" üzrə {candidate} təklif olunan vaxta \"uyğun deyil\" dedi və boş vaxtlarını yazdı: {note}\n"
            "Sistem təqviminizdə uyğun boş vaxtı tapıb müsahibəni yerləşdirdi: {when}.\nYer/link: {location}\n"
            "Namizədə təsdiq məktubu göndərildi, Müsahibələr səhifəsi yeniləndi.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{company} ATS: interview booked automatically",
            "Hello {name},\n\n{candidate} could not attend the proposed time for \"{vacancy}\" and shared their availability: {note}\n"
            "The system found a free slot in your calendar and booked the interview: {when}.\nPlace/link: {location}\n"
            "The candidate received a confirmation email.\n\n" + _SIGN_EN,
        ),
    },
    "interview_cancelled": {
        "az": (
            "{vacancy}: müsahibə ləğv edildi",
            "Salam {name},\n\n{reason_text}Təəssüf ki, \"{vacancy}\" vakansiyası üzrə planlaşdırılan müsahibə ({when}) baş tutmayacaq. "
            "Vaxt ayırdığınız və maraq göstərdiyiniz üçün təşəkkür edirik.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: interview cancelled",
            "Hello {name},\n\n{reason_text}Unfortunately, the planned interview for \"{vacancy}\" ({when}) will not take place. "
            "Thank you for your time and interest.\n\n" + _SIGN_EN,
        ),
    },
    "candidate_rejected": {
        "az": (
            "{vacancy}: müraciətiniz barədə qərar",
            "Salam {name},\n\nTəəssüf ki, seçim/müsahibə mərhələsinin nəticəsinə əsasən bu dəfə müraciətiniz müsbət qiymətləndirilmədi. Vaxt ayırdığınız və maraq göstərdiyiniz üçün təşəkkür edirik.\n\n" + _SIGN_AZ,
        ),
        "en": (
            "{vacancy}: update on your application",
            "Hello {name},\n\nUnfortunately, following the interview/selection process, we will not be moving forward with your application this time. Thank you for your time and interest.\n\n" + _SIGN_EN,
        ),
    },
}

# Texniki məktublar: məzmunda link/token ola bilər, bazada saxlanmır
HR_NOTICES = {"portal_activity", "slot_booked", "slot_auto_booked", "interview_calendar_deleted", "slot_declined", "offer_response_accepted", "offer_response_declined"}
ACCOUNT_KINDS = {"portal_activity", "slot_auto_booked", "interview_calendar_deleted", "interview_unavailable", "interview_no_overlap", "interview_cancelled", "verify_registration", "new_registration", "registration_approved", "registration_rejected", "verify_account", "confirm_action", "account_changed", "new_device", "lockout_alert", "approval_request", "approval_result", "slot_booked", "slot_declined", "candidate_rejected", "candidate_offer", "offer_response_accepted", "offer_response_declined"}  # limiti endpoint səviyyəsində var
SYSTEM_KINDS = {"ack", "erasure_confirm", "password_reset"} | ACCOUNT_KINDS
HR_KINDS = {"invite", "reject", "offer", "talent_invite", "custom", "status_update"}
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def pick_lang(lang: str | None) -> str:
    return "az" if (lang or "az").lower().startswith("az") else "en"


def render(kind: str, lang: str | None, ctx: dict) -> tuple[str, str]:
    """Şablonu doldurur. str.format işlətmir: namizədin adındakı {…} kimi mətn heç nəyi pozmasın."""
    tpl = TEMPLATES.get(kind)
    if not tpl:
        raise MailError("Yanlış email növü")
    subject, body = tpl[pick_lang(lang)]
    values = {"company": company(), **{k: clean_line(v, 300) if k != "time_block" else str(v or "") for k, v in ctx.items()}}
    sub = lambda text: PLACEHOLDER.sub(lambda m: values.get(m.group(1), ""), text)  # noqa: E731
    # ad məlum deyilsə "Salam ," qalmasın
    body = re.sub(r"^(Salam|Hello) ,", r"\1,", sub(body), flags=re.M)
    return clean_line(sub(subject)), body.strip() + "\n"


# ---------------------------------------------------------------- outbox
def _recent_to(c, to: str, kinds, hours: int = 24) -> int:
    marks = ",".join("?" for _ in kinds)
    return c.execute(
        f"SELECT COUNT(*) n FROM outbox WHERE lower(to_email)=? AND kind IN ({marks}) "
        f"AND status='sent' AND created_at >= datetime('now', ?)",
        (to.lower(), *kinds, f"-{hours} hours"),
    ).fetchone()["n"]


def reap_stale(minutes: int = 10) -> int:
    """Proses göndəriş zamanı dayandısa sətir 'sending'-də qalır. Məktubun çatıb-çatmadığı məlum deyil,
    ona görə avtomatik təkrar GÖNDƏRİLMİR (dublikat riski): 'uncertain' olur, HR qərar verir."""
    with db.conn() as c:
        cur = c.execute(
            "UPDATE outbox SET status='uncertain', error=? WHERE status='sending' AND COALESCE(state_at,0) < ?",
            ("Göndəriş zamanı proses dayandı: məktubun çatıb-çatmadığı məlum deyil. Namizədin çatdırıb-çatdırmadığını yoxlayın, lazım olsa yenidən göndərin", __import__("time").time() - int(minutes) * 60),
        )
        return cur.rowcount


def row_dict(r) -> dict:
    return {k: r[k] for k in ("id", "candidate_id", "kind", "to_email", "subject", "body", "status", "error",
                              "created_by", "approved_by", "created_at", "sent_at")}


def create_draft(c, candidate_id: int, kind: str, to: str, subject: str, body: str, actor: str) -> int:
    if kind not in HR_KINDS:
        raise MailError("Yanlış email növü")
    to = clean_line(to)
    if not valid_email(to):
        raise MailError("Namizədin email ünvanı yoxdur və ya yanlışdır")
    subject, body = clean_line(subject), str(body or "").strip()
    if not subject or not body:
        raise MailError("Mövzu və mətn boş ola bilməz")
    cur = c.execute(
        "INSERT INTO outbox(candidate_id, kind, to_email, subject, body, status, created_by) VALUES(?,?,?,?,?, 'draft', ?)",
        (candidate_id, kind, to, subject, body[:8000], actor),
    )
    db.log_event(c, candidate_id, "email", f"Qaralama yaradıldı: {subject[:80]}", actor=actor)
    return cur.lastrowid


def update_draft(c, mid: int, subject: str, body: str) -> None:
    subject, body = clean_line(subject), str(body or "").strip()
    if not subject or not body:
        raise MailError("Mövzu və mətn boş ola bilməz")
    cur = c.execute(
        "UPDATE outbox SET subject=?, body=? WHERE id=? AND status IN ('draft','failed') AND kind IN ('invite', 'reject', 'offer', 'talent_invite', 'custom', 'status_update')", (subject, body[:8000], mid)
    )
    if cur.rowcount == 0:
        raise MailError("Yalnız göndərilməmiş qaralama redaktə olunur")


def cancel_draft(c, mid: int) -> None:
    cur = c.execute("DELETE FROM outbox WHERE id=? AND status IN ('draft','failed') AND kind IN ('invite', 'reject', 'offer', 'talent_invite', 'custom', 'status_update')", (mid,))
    if cur.rowcount == 0:
        raise MailError("Yalnız göndərilməmiş qaralama silinir")


def send_draft(mid: int, approver: str) -> dict:
    """HR təsdiqi ilə göndərir. Eyni məktub iki dəfə getməsin deyə sətir əvvəlcə 'sending' kimi tutulur."""
    with db.conn() as c:
        cur = c.execute(
            "UPDATE outbox SET status='sending', state_at=?, approved_by=?, error=NULL WHERE id=? AND status IN ('draft','failed') AND kind IN ('invite', 'reject', 'offer', 'talent_invite', 'custom', 'status_update')",
            (__import__('time').time(), approver, mid),
        )
        if cur.rowcount == 0:
            raise MailError("Bu məktub artıq göndərilib və ya tapılmadı")
        r = c.execute("SELECT * FROM outbox WHERE id=?", (mid,)).fetchone()
        if r["kind"] != "custom" and _recent_to(c, r["to_email"], HR_KINDS, 1) >= 5:
            c.execute("UPDATE outbox SET status='draft' WHERE id=?", (mid,))
            raise MailError("Bu ünvana son saatda çox məktub göndərilib")
        body = with_portal(c, r["candidate_id"], r["to_email"], r["body"])
        if body != r["body"]:  # təkrar cəhddə də eyni mətn getsin
            c.execute("UPDATE outbox SET body=? WHERE id=?", (body[:9000], mid))
    try:
        with msgkey(f"outbox:{mid}"):
            send_smtp(r["to_email"], r["subject"], body)
    except MailError as e:
        with db.conn() as c:
            c.execute(
                "UPDATE outbox SET status=CASE WHEN status='superseded' "
                "THEN 'superseded' ELSE ? END, error=? WHERE id=?",
                (failure_status(e), _safe_error(e), mid),
            )
            if r["kind"] == "invite" and failure_status(e) == "failed":
                _enqueue_retry(c, mid, "")
            db.log_event(c, r["candidate_id"], "email", f"Göndərilmədi: {str(e)[:120]}", actor=approver)
        raise
    with db.conn() as c:
        c.execute("UPDATE outbox SET status='sent', sent_at=CURRENT_TIMESTAMP WHERE id=?", (mid,))
        db.log_event(c, r["candidate_id"], "email", f"Göndərildi ({r['kind']}): {r['subject'][:80]}", actor=approver)
        out = c.execute("SELECT * FROM outbox WHERE id=?", (mid,)).fetchone()
    return row_dict(out)


PORTAL_KINDS = {"ack", "candidate_rejected", "interview_unavailable", "interview_no_overlap", "interview_cancelled", "candidate_offer"}


def with_portal(c, candidate_id, to: str, body: str, lang: str | None = None) -> str:
    """Namizədə gedən məktubun sonuna şəxsi portal linkini əlavə edir (sual vermək və əlavə sənəd göndərmək üçün).
    Yalnız alıcı namizədin özüdürsə; HR bildirişlərinə əlavə olunmur. Link artıq varsa təkrarlanmır."""
    if not candidate_id or not body or "/status.html?token=" in body:
        return body
    base = base_url()
    if not base:
        return body
    r = c.execute("SELECT email FROM candidates WHERE id=?", (candidate_id,)).fetchone()
    if not r or (r["email"] or "").strip().casefold() != (to or "").strip().casefold():
        return body
    import hiring
    link = f"{base}/status.html?token={hiring.ensure_track(c, candidate_id)}"
    en = (lang or "").lower().startswith("en") or (lang is None and body.lstrip().startswith(("Hello", "Dear", "Hi ")))
    if en:
        note = ("\n---\nIf you have any questions or would like to send additional documents, please use your personal "
                f"candidate portal (no sign-in needed): {link}\n")
    else:
        note = ("\n---\nƏlavə suallarınız varsa və ya əlavə sənəd göndərmək istəyirsinizsə, bu linkdən keçərək şəxsi "
                f"namizəd portalınızda qeyd edin (giriş tələb olunmur): {link}\n")
    return body.rstrip("\n") + "\n" + note


def send_system(kind: str, to: str, ctx: dict, lang: str | None = None, candidate_id: int | None = None) -> str:
    """Texniki məktub (təsdiq, sıfırlama). Qaytarır: 'sent' | 'skipped' | 'limited' | 'failed'.
    Məzmun bazada saxlanmır, çünki içində birdəfəlik link ola bilər."""
    if kind not in SYSTEM_KINDS:
        raise MailError("Yanlış email növü")
    to = clean_line(to)
    if not configured():
        return Outcome("skipped", SKIP_REASONS["no_smtp"])
    if not valid_email(to):
        return Outcome("skipped", SKIP_REASONS["bad_email"])
    subject, body = render(kind, lang, ctx)
    with db.conn() as c:
        if kind in PORTAL_KINDS:
            body = with_portal(c, candidate_id, to, body, lang)
        if kind not in ACCOUNT_KINDS and _recent_to(c, to, SYSTEM_KINDS - ACCOUNT_KINDS, 24) >= 3:
            return Outcome("limited", "Bu ünvana 24 saatda 3 texniki məktub göndərilib")
        cur = c.execute(
            "INSERT INTO outbox(candidate_id, kind, to_email, subject, body, status, created_by, state_at) VALUES(?,?,?,?,?, 'sending', 'sistem', ?)",
            (candidate_id, kind, to, subject, "[texniki məktub, məzmun saxlanmır]", __import__("time").time()),
        )
        mid = cur.lastrowid
    try:
        with msgkey(f"outbox:{mid}"):
            send_smtp(to, subject, body)
    except MailError as e:
        with db.conn() as c:
            c.execute("UPDATE outbox SET status=?, error=? WHERE id=?", (failure_status(e), _safe_error(e), mid))
            if failure_status(e) == "failed" and kind in ({"candidate_offer", "candidate_rejected", "interview_unavailable", "interview_no_overlap", "interview_cancelled"} | HR_NOTICES):
                _enqueue_retry(c, mid, body)
        return Outcome(failure_status(e), _safe_error(e))
    with db.conn() as c:
        c.execute("UPDATE outbox SET status='sent', sent_at=CURRENT_TIMESTAMP WHERE id=?", (mid,))
    return "sent"


def send_custom_system(kind: str, to: str, subject: str, body: str, candidate_id: int | None = None) -> str:
    """HR nəticə məktubunu birbaşa göndərir və outbox-da qeydə alır."""
    if kind != "candidate_offer":
        raise MailError("Yanlış sistem məktubu")
    to = clean_line(to)
    if not configured():
        return Outcome("skipped", SKIP_REASONS["no_smtp"])
    if not valid_email(to):
        return Outcome("skipped", SKIP_REASONS["bad_email"])
    subject = clean_line(subject, 250)
    body = str(body or "")[:10000]
    with db.conn() as c:
        body = with_portal(c, candidate_id, to, body)
        if _recent_to(c, to, {"candidate_offer"}, 24) >= 5:
            return Outcome("limited", "Bu ünvana 24 saatda 5 iş təklifi məktubu artıq göndərilib")
        mid = c.execute(
            "INSERT INTO outbox(candidate_id, kind, to_email, subject, body, status, created_by, state_at) VALUES(?,?,?,?,?, 'sending', 'sistem', ?)",
            (candidate_id, kind, to, subject, "[texniki məktub, məzmun saxlanmır]", __import__("time").time()),
        ).lastrowid
    try:
        with msgkey(f"outbox:{mid}"):
            send_smtp(to, subject, body)
    except MailError as e:
        with db.conn() as c:
            c.execute("UPDATE outbox SET status=?, error=? WHERE id=?", (failure_status(e), _safe_error(e), mid))
            if failure_status(e) == "failed" and kind in {"candidate_offer", "candidate_rejected"}:
                _enqueue_retry(c, mid, body)
        return Outcome(failure_status(e), _safe_error(e))
    with db.conn() as c:
        c.execute("UPDATE outbox SET status='sent', sent_at=CURRENT_TIMESTAMP WHERE id=?", (mid,))
    return "sent"


def list_for_candidate(c, cid: int) -> list[dict]:
    rows = c.execute("SELECT * FROM outbox WHERE candidate_id=? ORDER BY id DESC", (cid,)).fetchall()
    return [row_dict(r) for r in rows]


def purge_system_rows(c, days: int = 30) -> None:
    """Namizədə bağlı olmayan texniki qeydlər (məsələn sıfırlama) uzun saxlanmasın."""
    c.execute("DELETE FROM outbox WHERE candidate_id IS NULL AND created_at < datetime('now', ?)", (f"-{days} days",))


# ---------------------------------------------------------------- diaqnostika
def diagnose(test_to: str = "") -> dict:
    """SMTP-ni addım-addım yoxlayır (DNS → bağlantı → TLS → giriş). test_to verilərsə, sınaq məktubu da göndərir.
    Parol heç vaxt nəticəyə düşmür."""
    import socket
    steps, ok = [], True

    def add(name, good, info=""):
        nonlocal ok
        steps.append({"step": name, "ok": bool(good), "info": _safe_error(info) if info else ""})
        ok = ok and bool(good)
        return bool(good)

    host, sender = _env("SMTP_HOST"), _env("MAIL_FROM")
    port = int(_env("SMTP_PORT", "587") or 587)
    security = _env("SMTP_SECURITY", "starttls").lower()
    add("SMTP_HOST yazılıb", host, "" if host else ".env-də SMTP_HOST boşdur")
    add("MAIL_FROM yazılıb və düzgündür", valid_email(sender), "" if valid_email(sender) else "MAIL_FROM boşdur və ya yanlışdır")
    add("PUBLIC_BASE_URL yazılıb (məktubdakı linklər üçün)", base_url().startswith("http"), "" if base_url() else "Offer linkləri boş domenlə gedər")
    if _env("SMTP_USER"):
        add("SMTP_PASSWORD yazılıb", bool(os.getenv("SMTP_PASSWORD")), "" if os.getenv("SMTP_PASSWORD") else "SMTP_USER var, parol yoxdur")
    if not host:
        return {"ok": False, "steps": steps}
    try:
        ip = socket.gethostbyname(host)
        add("DNS", True, ip)
    except OSError as e:
        add("DNS", False, str(e))
        return {"ok": False, "steps": steps}
    try:
        ctx = ssl.create_default_context()
        server = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) if security == "ssl" else smtplib.SMTP(host, port, timeout=15)
        with server:
            add(f"Bağlantı {host}:{port} ({security})", True)
            if security == "starttls":
                server.starttls(context=ctx)
                add("STARTTLS", True)
            if _env("SMTP_USER"):
                try:
                    server.login(_env("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
                    add("Giriş (login)", True)
                except smtplib.SMTPAuthenticationError as e:
                    add("Giriş (login)", False, f"Provayder girişi rədd etdi: {e}")
            if test_to:
                if not valid_email(test_to):
                    add("Sınaq ünvanı", False, "Email ünvanı yanlışdır")
                elif ok:
                    try:
                        send_smtp(test_to, "ATS sınaq məktubu", "Bu, ATS email diaqnostikasının sınaq məktubudur. Əgər bunu oxuyursunuzsa, SMTP düzgün işləyir.")
                        add("Sınaq məktubu göndərildi", True, test_to)
                    except MailError as e:
                        add("Sınaq məktubu göndərildi", False, str(e))
    except (smtplib.SMTPException, OSError) as e:
        add("Bağlantı", False, str(e))
    return {"ok": ok, "steps": steps}


def recent_problems(limit: int = 20) -> list[dict]:
    with db.conn() as c:
        rows = c.execute("SELECT id, candidate_id, kind, to_email, status, error, created_at FROM outbox WHERE status IN ('failed','uncertain') ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{k: r[k] for k in r.keys()} for r in rows]
