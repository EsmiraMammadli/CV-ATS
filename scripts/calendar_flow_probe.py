"""REAL calendar E2E on provider staging (Google or Outlook) using the ATS's own HTTP flow.

Yalnız izolə edilmiş staging-də (ATS_PROVIDER_STAGING=1) və HR-ın qoşduğu TEST təqvim hesabı ilə işləyir:
  1. Sintetik vakansiya + sintetik namizəd (email = ATS_TEST_RECIPIENT)
  2. HR müsahibə vaxtı təklif edir (autoflow.find_slot: iş saatı + təqvim boşluğu)
  3. Namizəd "Uyğundur" deyir  -> booked -> təqvimdə hadisə yaranır, vaxt məşğul görünür
  4. HR ləğv edir                  -> hadisə silinir
  5. HR yeni vaxt təklif edir, namizəd təsdiqdən ƏVVƏL başqa vaxt istəyir -> AUTO_RESCHEDULE bron edir (son təklif),
     yeni hadisə yaranır; ikinci dəyişiklik 409 ilə bloklanır
  6. HR ləğv edir                  -> hadisə silinir, vaxt boşalır
  6. Sintetik namizəd, vakansiya və müvəqqəti sessiya silinir
Məktublar staging qoruyucusu ilə yalnız təsdiqli test alıcısına [ATS TEST] mövzusu ilə gedir.

  docker compose ... exec -T app python scripts/calendar_flow_probe.py google --hr hr --test-calendar-account test@gmail.com
Çıxış: CAL_FLOW=PASSED (kod 0) və ya CAL_FLOW=FAILED step=<addım> (kod 1). Token, link və email çap olunmur.
"""
import argparse
import io
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("provider", choices=("google", "microsoft"))
    ap.add_argument("--hr", required=True)
    ap.add_argument("--test-calendar-account", required=True)
    ap.add_argument("--timeout", type=int, default=90)
    args = ap.parse_args()
    os.chdir(ROOT)  # main.py static/ qovluğunu nisbi yolla açır
    if os.getenv("ATS_PROVIDER_STAGING") != "1":
        print("CAL_FLOW=REFUSED (yalnız provider staging)")
        return 2
    recipient = (os.getenv("ATS_TEST_RECIPIENT") or "").strip()
    if not recipient:
        print("CAL_FLOW=REFUSED (ATS_TEST_RECIPIENT yoxdur)")
        return 2

    import docx
    from fastapi.testclient import TestClient
    import auth
    import autoflow
    import calsync
    import db
    import durable
    import hiring
    import main as app_main
    import sessions

    step = "setup"
    created = {"vacancy": None, "candidate": None, "sid": None}
    uid = None

    def poll(fn, what):
        t0 = time.time()
        while time.time() - t0 < args.timeout:
            if fn():
                return True
            durable.kick()
            time.sleep(2)
        raise RuntimeError("timeout: " + what)

    def cal_json(sched_id):
        with db.conn() as c:
            r = c.execute("SELECT cal_json FROM schedules WHERE id=?", (sched_id,)).fetchone()
        return r["cal_json"] if r else None

    def check(cond, label):
        print(("PASS " if cond else "FAIL ") + label, flush=True)
        if not cond:
            raise RuntimeError(label)

    with TestClient(app_main.app) as client:
        try:
            with db.conn() as c:
                hr = c.execute("SELECT u.id, u.password_hash, l.account_email FROM users u JOIN calendar_links l ON l.user_id=u.id "
                               "WHERE u.active=1 AND u.role IN ('admin','hr') AND lower(u.username)=lower(?) AND l.provider=?",
                               (args.hr, args.provider)).fetchone()
                if not hr or (hr["account_email"] or "").casefold() != args.test_calendar_account.casefold():
                    print("CAL_FLOW=REFUSED (HR və test təqvim hesabı uyğun gəlmir)")
                    return 2
                uid = hr["id"]
                created["sid"] = sessions.create(c, uid, "127.0.0.1", "calendar-flow-probe")
            client.cookies.set("ats_session", auth.make_token(app_main.SECRET_KEY, uid, hr["password_hash"], ttl=1800, sid=created["sid"]))

            step = "vacancy"
            r = client.post("/api/vacancies", json={"title": "[ATS TEST] Calendar flow", "description": "Synthetic",
                                                    "criteria": {"must_have": [], "scored": [{"name": "Test", "description": "Test", "weight": 100}]}})
            check(r.status_code == 200, "sintetik vakansiya")
            created["vacancy"] = r.json()["id"]
            d = docx.Document()
            d.add_paragraph(f"ATS Test Namizəd\n{recipient}\nSintetik CV")
            buf = io.BytesIO()
            d.save(buf)
            r = client.post(f"/api/vacancies/{created['vacancy']}/candidates", data={"crossborder": "0"},
                            files=[("files", ("synthetic.docx", buf.getvalue(), "application/octet-stream"))])
            check(r.status_code == 200, "sintetik namizəd")
            created["candidate"] = r.json()[0]["id"]
            poll(lambda: client.get(f"/api/vacancies/{created['vacancy']}/progress").json().get("pending") == 0, "CV emalı")
            with db.conn() as c:
                c.execute("UPDATE candidates SET email=?, name=? WHERE id=?", (recipient, "ATS Test Namizəd", created["candidate"]))
                auto = [r["id"] for r in c.execute("SELECT id FROM schedules WHERE candidate_id=? AND status IN ('open','booked')",
                                                    (created["candidate"],))]
            for sched in auto:  # AUTO_PLAN artıq dəvət yaradıbsa, probun öz ssenarisi üçün ləğv edilir
                client.post(f"/api/schedules/{sched}/cancel")

            step = "propose"
            slot_a = autoflow.find_slot(uid, 45)
            check(slot_a is not None, "boş vaxt tapıldı (iş saatı + təqvim)")
            r = client.post(f"/api/candidates/{created['candidate']}/schedule",
                            json={"slots": [slot_a.strftime("%Y-%m-%dT%H:%M")], "duration_min": 45, "location": "[ATS TEST] New Life Plaza"})
            check(r.status_code == 200 and "token=" in (r.json().get("link") or ""), "HR vaxt təklif etdi")
            sched_a = r.json()["id"]
            token_a = r.json()["link"].split("token=", 1)[1]
            a_utc = slot_a - timedelta(hours=hiring.TZ_OFFSET)

            step = "book"
            anon = TestClient(app_main.app)
            r = anon.post(f"/api/public/schedule/{token_a}/respond", json={"response": "yes"})
            check(r.status_code == 200, "namizəd 'Uyğundur' dedi")
            poll(lambda: bool(cal_json(sched_a)), "hadisə yaradılması")
            check(True, f"{args.provider}: hadisə yaradıldı")
            check(calsync.busy_at(uid, a_utc, 45), "yaradılan vaxt təqvimdə məşğuldur")

            step = "cancel_a"
            r = client.post(f"/api/schedules/{sched_a}/cancel", json={"notify": False})
            check(r.status_code == 200, "HR təsdiqlənmiş müsahibəni ləğv etdi")
            poll(lambda: not cal_json(sched_a), "ləğvdən sonra hadisənin silinməsi")
            check(not calsync.busy_at(uid, a_utc, 45), "ləğv edilən vaxt təqvimdə boşaldı")

            step = "reschedule"
            slot_b = autoflow.find_slot(uid, 45)
            check(slot_b is not None, "yeni təklif üçün boş vaxt tapıldı")
            r = client.post(f"/api/candidates/{created['candidate']}/schedule",
                            json={"slots": [slot_b.strftime("%Y-%m-%dT%H:%M")], "duration_min": 45, "location": "[ATS TEST] New Life Plaza"})
            check(r.status_code == 200, "HR yeni vaxt təklif etdi")
            sched_b, token_b = r.json()["id"], r.json()["link"].split("token=", 1)[1]
            # R5: namizəd dəqiq vaxt yox, yalnız boş vaxt qeydi yazır; sistem qeydi oxuyub HR təqvimində boş vaxtı bron edir
            day = slot_b + timedelta(days=1)
            while day.weekday() > 4:
                day += timedelta(days=1)
            day_en = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")[day.weekday()]
            note = f"[ATS TEST] {day_en} 14:00-17:00"
            r = anon.post(f"/api/public/schedule/{token_b}/reschedule", json={"note": note})
            check(r.status_code == 200 and r.json().get("booked"), f"namizəd boş vaxt qeydi yazdı → avtomatik bron ({r.json().get('result') if r.status_code == 200 else r.status_code})")
            with db.conn() as c:
                new = c.execute("SELECT id, status, final, chosen_at FROM schedules WHERE candidate_id=? ORDER BY id DESC LIMIT 1",
                                (created["candidate"],)).fetchone()
            check(new and new["id"] != sched_b and new["status"] == "booked" and new["final"] == 1, "yeni vaxt bron edildi (son təklif)")
            c_utc = datetime.strptime(new["chosen_at"], "%Y-%m-%d %H:%M")
            c_local = c_utc + timedelta(hours=hiring.TZ_OFFSET)
            check(c_local.weekday() == day.weekday() and 14 <= c_local.hour < 17, f"bron qeydə uyğundur ({c_local:%a %H:%M})")
            poll(lambda: bool(cal_json(new["id"])), "yeni hadisənin yaradılması")
            check(not cal_json(sched_b), "təsdiqlənməmiş köhnə təklifin təqvim hadisəsi yoxdur")
            check(calsync.busy_at(uid, c_utc, 45), "yeni vaxt təqvimdə məşğuldur")
            r = anon.post(f"/api/public/schedule/{token_b}/reschedule", json={"note": note})
            check(r.status_code == 409, "ikinci dəfə vaxt dəyişmək mümkün deyil")

            step = "cancel"
            r = client.post(f"/api/schedules/{new['id']}/cancel", json={"notify": False})
            check(r.status_code == 200, "HR müsahibəni ləğv etdi")
            poll(lambda: not cal_json(new["id"]), "ləğvdən sonra hadisənin silinməsi")
            check(not calsync.busy_at(uid, c_utc, 45), "ləğv edilən vaxt boşaldı")
            print("CAL_FLOW=PASSED provider=" + args.provider)
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"CAL_FLOW=FAILED step={step} ({type(exc).__name__}: {str(exc)[:120]})")
            return 1
        finally:
            # Təmizlik: qalan təqvim hadisələri, sintetik namizəd/vakansiya, müvəqqəti sessiya
            try:
                if created["candidate"]:
                    with db.conn() as c:
                        left = [r["id"] for r in c.execute("SELECT id FROM schedules WHERE candidate_id=? AND cal_json IS NOT NULL",
                                                           (created["candidate"],))]
                    for sched in left:
                        calsync.unsync_booking(sched, strict=True)
                if created["vacancy"]:  # vakansiya silinəndə sintetik namizəd, CV faylı və tarixçəsi də silinir
                    client.delete(f"/api/vacancies/{created['vacancy']}")
                if created["sid"] and uid:
                    with db.conn() as c:
                        sessions.revoke(c, uid, created["sid"])
            except Exception as exc:  # noqa: BLE001
                print(f"CLEANUP_WARNING {type(exc).__name__} — test hadisəsini təqvimdən əllə yoxlayın")


if __name__ == "__main__":
    sys.exit(main())
