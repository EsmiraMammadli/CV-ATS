"""scripts/calendar_flow_probe.py üçün MOCK test.

Google Calendar / Microsoft Graph burada yaddaşdakı saxta təqvimlə əvəz olunur (real provayder DEYİL).
Məqsəd: probun ATS axınını (təklif → bron → hadisə → boş vaxt qeydi ilə yeni vaxt → köhnə hadisənin silinməsi → ləğv → təmizlik)
düzgün sürdüyünü və hər iki provayderin API formasını işlətdiyini yoxlamaq. Real sübut staging-də
həmin skriptin real test hesabı ilə icrasıdır.
"""
import importlib.util
import sys
from datetime import datetime
from pathlib import Path

import pytest

from test_features import env  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._d = status, data or {}
        self.headers = {"content-type": "application/json"}

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError("err", request=None, response=None)


class FakeCalendar:
    """Bir HR-ın yeganə test təqvimi. Hadisələr: id -> (start, end)."""

    def __init__(self, account):
        self.account, self.events, self.created, self.deleted = account, {}, 0, 0

    @staticmethod
    def _t(s):
        return datetime.strptime(s.rstrip("Z")[:19], "%Y-%m-%dT%H:%M:%S")

    def overlapping(self, start, end):
        a, b = self._t(start), self._t(end)
        return [i for i, (s, e) in self.events.items() if s < b and a < e]

    def post(self, url, **kw):
        if url.endswith("/token"):
            data = kw["data"]
            if "microsoftonline" in url and data.get("grant_type") == "refresh_token":
                assert "Calendars.ReadWrite" in data.get("scope", "")  # Microsoft yenilənməsində scope göndərilir
            return Resp(200, {"access_token": "acc", "refresh_token": "R"})
        body = kw.get("json") or {}
        if "googleapis" in url:
            eid = body.get("id") or f"g{len(self.events) + 1}"
            if eid in self.events:
                return Resp(409)
            self.events[eid] = (self._t(body["start"]["dateTime"]), self._t(body["end"]["dateTime"]))
        else:
            eid = f"m-{body.get('transactionId') or len(self.events)}"
            self.events[eid] = (self._t(body["start"]["dateTime"]), self._t(body["end"]["dateTime"]))
        self.created += 1
        return Resp(201, {"id": eid})

    def get(self, url, **kw):
        p = kw.get("params") or {}
        if "userinfo" in url or url.endswith("/v1.0/me"):
            return Resp(200, {"email": self.account, "mail": self.account})
        iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
        if url.endswith("/calendars/primary/events"):
            return Resp(200, {"items": [{"status": "confirmed", "start": {"dateTime": iso(self.events[i][0]) + "Z"}, "end": {"dateTime": iso(self.events[i][1]) + "Z"}}
                                        for i in self.overlapping(p["timeMin"], p["timeMax"])]})
        if url.endswith("/me/calendarView"):
            return Resp(200, {"value": [{"showAs": "busy", "isCancelled": False, "start": {"dateTime": iso(self.events[i][0]) + ".0000000"}, "end": {"dateTime": iso(self.events[i][1]) + ".0000000"}}
                                        for i in self.overlapping(p["startDateTime"], p["endDateTime"])]})
        return Resp(404)

    def delete(self, url, **kw):
        eid = url.rsplit("/", 1)[1]
        if self.events.pop(eid, None):
            self.deleted += 1
        return Resp(204)

    def put(self, url, **kw):
        return Resp(200, {"id": url.rsplit("/", 1)[1]})


@pytest.mark.parametrize("provider", ["google", "microsoft"])
def test_calendar_flow_probe_against_fake_provider(env, monkeypatch, capsys, provider):  # noqa: F811
    import calsync
    import db
    import main

    account = "hr.test@example.com"
    fake = FakeCalendar(account)
    for verb in ("post", "get", "delete", "put"):
        monkeypatch.setattr(calsync.httpx, verb, getattr(fake, verb))
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "gid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "gsecret")
    monkeypatch.setenv("MS_CLIENT_ID", "mid")
    monkeypatch.setenv("MS_CLIENT_SECRET", "msecret")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver")
    monkeypatch.setenv("ATS_PROVIDER_STAGING", "1")
    monkeypatch.setenv("ATS_TEST_RECIPIENT", "approved.test@example.com")
    for k, v in {"AUTO_RESCHEDULE": "1", "AUTO_NOTE_PLACEMENT": "1", "AUTO_AVAILABILITY_AI": "0", "AUTO_PLAN": "0", "AUTO_INTERVIEW_STAGE": "0", "AUTO_INTERVIEW_MAIL": "0",
                 "CHECK_INTERVIEW_CALENDAR": "1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("hiring._send", lambda *a, **kw: None)

    with db.conn() as c:
        uid = c.execute("INSERT INTO users(username, email, password_hash, role, active, approval, email_verified) "
                        "VALUES('hr','hr@example.com',?, 'hr', 1, 'approved', 1)", (main.auth.hash_password("Hr-passw0rd!1"),)).lastrowid
        c.execute("INSERT INTO calendar_links(user_id, provider, account_email, refresh_token_enc) VALUES(?,?,?,?)",
                  (uid, provider, account, calsync._enc("REFRESH")))

    spec = importlib.util.spec_from_file_location("calendar_flow_probe", ROOT / "scripts" / "calendar_flow_probe.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    monkeypatch.setattr(sys, "argv", ["probe", provider, "--hr", "HR", "--test-calendar-account", account, "--timeout", "20"])
    rc = probe.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert f"CAL_FLOW=PASSED provider={provider}" in out
    assert fake.created == 2 and fake.deleted == 2 and not fake.events   # A və C yaradıldı, hər ikisi silindi
    with db.conn() as c:
        assert c.execute("SELECT COUNT(*) n FROM vacancies").fetchone()["n"] == 0     # təmizlik
        assert c.execute("SELECT COUNT(*) n FROM candidates").fetchone()["n"] == 0
        # probun müvəqqəti sessiyası ləğv edilib
        assert c.execute("SELECT COUNT(*) n FROM sessions WHERE user_id=? AND revoked_at IS NULL", (uid,)).fetchone()["n"] == 0
    assert "token=" not in out and "approved.test@example.com" not in out   # gizli məlumat çap olunmur


def test_calendar_flow_probe_refuses_outside_staging(env, monkeypatch, capsys):  # noqa: F811
    monkeypatch.delenv("ATS_PROVIDER_STAGING", raising=False)
    spec = importlib.util.spec_from_file_location("calendar_flow_probe", ROOT / "scripts" / "calendar_flow_probe.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    monkeypatch.setattr(sys, "argv", ["probe", "google", "--hr", "hr", "--test-calendar-account", "x@example.com"])
    assert probe.main() == 2
    assert "REFUSED" in capsys.readouterr().out

