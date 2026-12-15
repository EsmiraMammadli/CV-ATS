"""R3 brauzer reqressiyası: dəvət, vaxt zonası və namizədin yeni vaxt seçicisi.
1) HR dəvət yaradır; Email tabında vaxt Bakı vaxtı ilə göstərilir (UTC+4).
2) İkinci "Bir vaxt təklif et" -> təsdiq pəncərəsi; "Cancel" -> ikinci məktub YARANMIR.
3) Namizəd səhifəsi (R5): yalnız boş vaxt qeydi (dəqiq vaxt seçicisi yoxdur); boş qeyd -> xəta; "Hər gün 14:00-dan sonra" -> avtomatik bron.
İstifadə: python scripts/browser_r3_schedule.py <cv-ats-final> <chrome> [screenshot_dir]
Birdəfəlik lokal SQLite + uvicorn, sintetik məlumat."""
import io, os, secrets, socket, subprocess, sys, tempfile, time
from datetime import datetime, timedelta, timezone
import httpx, docx
from playwright.sync_api import sync_playwright

root, chrome = sys.argv[1], sys.argv[2]
shots = sys.argv[3] if len(sys.argv) > 3 else None


def workday(days_ahead, hour):
    d = datetime.now(timezone.utc) + timedelta(hours=4, days=days_ahead)
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d.replace(hour=hour, minute=0, second=0, microsecond=0)


with tempfile.TemporaryDirectory() as tmp:
    pw = secrets.token_urlsafe(20)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    env.update(PYTHONPATH=root, DB_PATH=f"{tmp}/db", UPLOAD_DIR=f"{tmp}/up", BACKUP_DIR=f"{tmp}/bk", BACKUP_ENABLED="0",
               COOKIE_SECURE="0", ADMIN_PASSWORD=pw, SECRET_KEY=secrets.token_hex(32), PYTHON_DOTENV_DISABLED="1",
               AUTO_RESCHEDULE="1", AUTO_NOTE_PLACEMENT="1", AUTO_AVAILABILITY_AI="0", CHECK_INTERVIEW_CALENDAR="0", AUTO_INTERVIEW_MAIL="0")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    base = f"http://127.0.0.1:{port}"
    env["PUBLIC_BASE_URL"] = base
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port), "--host", "127.0.0.1"], env=env, cwd=root,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = True
    try:
        for _ in range(100):
            try:
                if httpx.get(base + "/healthz", trust_env=False).is_success: break
            except httpx.HTTPError: pass
            time.sleep(.1)
        with httpx.Client(base_url=base, trust_env=False) as c:
            c.post("/api/login", json={"username": "admin", "password": pw}).raise_for_status()
            crit = {"must_have": [], "scored": [{"name": "Python", "description": "", "weight": 100}]}
            vid = c.post("/api/vacancies", json={"title": "Python Developer", "description": "", "criteria": crit}).json()["id"]
            d = docx.Document(); d.add_paragraph("Test Namizəd r3.test@example.org " + "x" * 120); b = io.BytesIO(); d.save(b)
            cid = c.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""},
                         files=[("files", ("Test_Namized.docx", b.getvalue(), "application/octet-stream"))]).json()[0]["id"]
            for _ in range(50):
                if c.get(f"/api/candidates/{cid}").json().get("email"): break
                time.sleep(.1)
        with sync_playwright() as pwr:
            br = pwr.chromium.launch(executable_path=chrome)
            page = br.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(base + "/"); page.locator("#un").fill("admin"); page.locator("#pw").fill(pw); page.locator("#btnLogin").click()
            page.locator("#login").wait_for(state="hidden", timeout=15000)
            page.evaluate(f"(async()=>{{await loadVacancies({vid});S.dtab='sched';await openDrawer({cid},true)}})()")
            page.locator("#sl0").wait_for(timeout=10000)
            first = workday(3, 10)
            page.locator("#sl0").fill(first.strftime("%Y-%m-%dT%H:%M"))
            page.get_by_role("button", name="Bir vaxt təklif et və link yarat").click()
            # Email tabında qaralama yaranır; mətn "link 2 gün"; tarixlər (vakansiya "yaradılıb") Bakı vaxtı ilə
            page.get_by_text("Göndəriş tarixçəsi").wait_for(timeout=10000)
            draft_ok = "link 2 gün etibarlıdır" in page.locator("#drawer textarea").first.input_value()
            meta = page.locator("#vacMeta").inner_text()
            now_baku = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%Y-%m-%d %H:")
            now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:")
            baku_ok = now_baku in meta and now_utc not in meta
            print("INVITE_LINK_2_DAYS=" + ("OK" if draft_ok else "FAIL"))
            print("UI_TIME_BAKU=" + ("OK" if baku_ok else f"FAIL {meta!r}"))
            ok &= draft_ok and baku_ok
            if shots: page.screenshot(path=f"{shots}/r3-invite-draft.png")
            # R5.1: dəvət göndərildikdən sonra forma kilidlidir — vaxt sahəsi dolu və dəyişdirilmir, yenidən göndərmə düyməsi yoxdur
            page.evaluate(f"(async()=>{{S.dtab='sched';await openDrawer({cid},true)}})()")
            page.get_by_role("button", name="Dəvət artıq göndərilib").wait_for(timeout=10000)
            page.wait_for_timeout(500)
            sl = page.locator("#sl0")
            locked = sl.is_disabled() and sl.input_value() == first.strftime("%Y-%m-%dT%H:%M") \
                and page.get_by_role("button", name="Bir vaxt təklif et və link yarat").count() == 0 \
                and page.get_by_role("button", name="Avtomatik boş vaxt seç və dəvət göndər").count() == 0
            import sqlite3
            con = sqlite3.connect(f"{tmp}/db")
            invites = con.execute("SELECT COUNT(*) FROM outbox WHERE candidate_id=? AND kind='invite'", (cid,)).fetchone()[0]
            token = con.execute("SELECT token FROM schedules WHERE candidate_id=? AND status='open'", (cid,)).fetchone()[0]
            con.close()
            dlg_ok = locked and invites == 1
            print("SECOND_INVITE_BLOCKED=" + ("OK" if dlg_ok else f"FAIL locked={locked} invites={invites}"))
            ok &= dlg_ok
            if shots: page.screenshot(path=f"{shots}/r51-devet-gonderilib.png")
            page.close()
            # namizəd səhifəsi (R5): dəqiq vaxt seçicisi YOXDUR, yalnız boş vaxt qeydi
            for width in (390, 1440):
                cp = br.new_page(viewport={"width": width, "height": 900})
                cp.goto(f"{base}/schedule.html?token={token}")
                cp.locator("#no").click()   # "Uyğun deyil — başqa vaxt" paneli açır
                note = cp.locator("#rsNote")
                note.wait_for(timeout=5000)
                pickers = cp.locator("input[type=datetime-local], input[type=date], input[type=time]").count()
                cp.locator("#rsSend").click()
                err = cp.locator("#rsErr").inner_text()
                hint = cp.locator("#rsHint").inner_text()
                form_ok = pickers == 0 and note.is_visible() and "Boş olduğunuz" in err and "nahar" in hint
                print(f"RESCHEDULE_NOTE_ONLY_{width}=" + ("OK" if form_ok else f"FAIL pickers={pickers} err={err!r} hint={hint!r}"))
                ok &= form_ok
                if shots: cp.screenshot(path=f"{shots}/r5-reschedule-note-{width}.png")
                if width == 1440:
                    note.fill("Hər gün 14:00-dan sonra boşam")
                    cp.once("dialog", lambda dlg: dlg.accept())
                    cp.locator("#rsSend").click()
                    cp.locator("#booked").wait_for(timeout=15000)   # avtomatik bron -> yeni linkə keçid
                    con = sqlite3.connect(f"{tmp}/db")
                    old = con.execute("SELECT status, reschedule_at, reschedule_note FROM schedules WHERE token=?", (token,)).fetchone()
                    new = con.execute("SELECT chosen_at FROM schedules WHERE candidate_id=? AND status='booked' ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
                    con.close()
                    hour = (datetime.strptime(new[0], "%Y-%m-%d %H:%M") + timedelta(hours=4)).hour if new else -1
                    sent_ok = old[0] == "declined" and old[1] is None and "14:00" in (old[2] or "") and 14 <= hour < 18 and "token=" + token not in cp.url
                    print("RESCHEDULE_NOTE_AUTOBOOKED=" + ("OK" if sent_ok else f"FAIL old={old} new={new} url_changed={'token=' + token not in cp.url}"))
                    ok &= sent_ok
                    if shots: cp.screenshot(path=f"{shots}/r5-reschedule-booked-1440.png")
                cp.close()
            br.close()
    finally:
        p.terminate(); p.wait(10)
    print("R3_SCHEDULE_BROWSER=" + ("PASSED" if ok else "FAILED"))
    sys.exit(0 if ok else 1)
