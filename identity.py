"""Eyni şəxsi tanımaq üçün email, telefon və adın normallaşdırılması (heç bir asılılığı yoxdur)."""
import re

_AZ = str.maketrans({"ə": "e", "Ə": "e", "ı": "i", "İ": "i", "I": "i", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u",
                     "ç": "c", "Ç": "c", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g"})
# "Əli Rəşad oğlu Məmmədov" və "Əli Məmmədov" eyni ad sayılsın deyə "oğlu/qızı" və ondan əvvəlki ata adı atılır
_PATRONYMIC = {"oglu", "ogly", "ogli", "qizi", "kizi", "gizi"}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def norm_email(s) -> str | None:
    e = (s or "").strip().lower()
    if not _EMAIL_RE.match(e):
        return None
    local, dom = e.rsplit("@", 1)
    local = local.split("+")[0]          # ad+vakansiya@... eyni qutudur
    if dom in ("gmail.com", "googlemail.com"):
        local, dom = local.replace(".", ""), "gmail.com"
    return f"{local}@{dom}" if local else None


def norm_phone(s) -> str | None:
    """Rəqəmlər; +994 50 123 45 67, 050 123 45 67 və 501234567 eyni nömrədir (son 9 rəqəm)."""
    d = re.sub(r"\D", "", s or "")
    return d[-9:] if len(d) >= 9 else None


def norm_name(s) -> str | None:
    """Kiçik hərf, azərbaycan hərfləri sadələşdirilir, sözlər əlifba ilə düzülür ('Məmmədov Əli' = 'Əli Məmmədov').
    Təkcə bir söz olan ad qaytarılmır: çox təsadüfi uyğunluq verərdi."""
    raw = re.findall(r"[a-z]+", (s or "").translate(_AZ).lower())
    words = []
    for w in raw:
        if w in _PATRONYMIC:
            if words:
                words.pop()          # "Rəşad oğlu": ata adı da atılır
        elif len(w) > 1:
            words.append(w)
    return " ".join(sorted(words)) if len(words) >= 2 else None


def norms(name, email, phone) -> dict:
    return {"name_norm": norm_name(name), "email_norm": norm_email(email), "phone_norm": norm_phone(phone)}
