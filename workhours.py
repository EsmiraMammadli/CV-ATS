import os
from datetime import time, timedelta
from fastapi import HTTPException

MAX_AUTO_MIN = 45  # avtomatik yerləşdirmədə bir müsahibəyə ayrılan maksimum vaxt (dəq.)


def lunch():
    """Nahar fasiləsi (başlama, bitmə) və ya None. HR_LUNCH_START/HR_LUNCH_END; boş buraxılsa söndürülür."""
    s, e = os.getenv('HR_LUNCH_START', '12:00').strip(), os.getenv('HR_LUNCH_END', '13:00').strip()
    if not s or not e:
        return None
    try:
        a, b = time.fromisoformat(s), time.fromisoformat(e)
    except ValueError:
        return None
    return (a, b) if a < b else None


def overlaps_lunch(start, minutes):
    lu = lunch()
    if not lu:
        return False
    end = start + timedelta(minutes=minutes)
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    ls = day + timedelta(hours=lu[0].hour, minutes=lu[0].minute)
    le = day + timedelta(hours=lu[1].hour, minutes=lu[1].minute)
    return start < le and ls < end


def validate(start, minutes):
    days = {int(x) for x in os.getenv('HR_WORK_DAYS','0,1,2,3,4').split(',')}
    opening = time.fromisoformat(os.getenv('HR_WORK_START','09:00'))
    closing = time.fromisoformat(os.getenv('HR_WORK_END','18:00'))
    end = start + timedelta(minutes=minutes)
    if start.weekday() not in days or start.time() < opening or end.date()!=start.date() or end.time()>closing:
        raise HTTPException(400,'Müsahibə HR iş günləri və saatları daxilində olmalıdır')
    if overlaps_lunch(start, minutes):
        lu = lunch()
        raise HTTPException(400, f'Müsahibə nahar fasiləsinə ({lu[0]:%H:%M}–{lu[1]:%H:%M}) düşə bilməz')
