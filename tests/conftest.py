import pytest

# Stage 9 avtomatikası istehsalda defolt olaraq aktivdir; köhnə testlər isə əl ilə axını yoxlayır.
# Yeni avtomatika testləri bu dəyərləri monkeypatch.setenv ilə yenidən açır.
@pytest.fixture(autouse=True)
def _legacy_manual_flow(monkeypatch):
    for k in ("AUTO_INTERVIEW_STAGE", "CHECK_INTERVIEW_CALENDAR", "AUTO_PLAN", "AUTO_DECISIONS", "AUTO_RESCHEDULE"):
        monkeypatch.setenv(k, "0")
