"""R5.3 brauzer yoxlaması: panel müsahibə (müsahibəçi seçimi) və ümumi təqvim qeydi.
İstifadə: python scripts/browser_r53_panel.py <cv-ats-final> <chrome> [ekran şəkilləri qovluğu]
Lokal SQLite + uvicorn; real təqvim istifadə edilmir (CHECK_INTERVIEW_CALENDAR=0, SHARED_CALENDAR_USER=admin qoşulmamış)."""
import io, os, secrets, socket, sqlite3, subprocess, sys, tempfile, time
from datetime import datetime, timedelta, timezone
import docx, httpx
from playwright.sync_api import sync_playwright
root, chrome = sys.argv[1], sys.argv[2]
shots = sys.argv[3] if len(sys.argv) > 3 else ""
ok = True


def check(name, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("OK   " if cond else "FAIL ") + name + ("" if cond else f" — {detail}"), flush=True)


with tempfile.TemporaryDirectory() as tmp:
    pw = secrets.token_urlsafe(20)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    env.update(PYTHONPATH=root, DB_PATH=f"{tmp}/db", UPLOAD_DIR=f"{tmp}/up", BACKUP_DIR=f"{tmp}/bk", BACKUP_ENABLED="0",
               COOKIE_SECURE="0", ADMIN_PASSWORD=pw, SECRET_KEY=secrets.token_hex(32), PYTHON_DOTENV_DISABLED="1",
               CHECK_INTERVIEW_CALENDAR="0", AUTO_PLAN="0", SHARED_CALENDAR_USER="admin")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    base = f"http://127.0.0.1:{port}"
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port), "--host", "127.0.0.1"], env=env, cwd=root,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                if httpx.get(base + "/healthz", trust_env=False).is_success: break
            except httpx.HTTPError: pass
            time.sleep(.1)
        with httpx.Client(base_url=base, trust_env=False) as c:
            c.post("/api/login", json={"username": "admin", "password": pw}).raise_for_status()
            for n in ("hr2", "hr3"):
                c.post("/api/users", json={"username": n, "password": "Aa1!" + "q" * 14, "role": "hr", "email": f"{n}@example.org"}).raise_for_status()
            crit = {"must_have": [], "scored": [{"name": "Python", "description": "", "weight": 100}]}
            vid = c.post("/api/vacancies", json={"title": "Panel testi", "description": "", "criteria": crit}).json()["id"]
            d = docx.Document(); d.add_paragraph("Panel Namizəd panel.test@example.org " + "x" * 120); b = io.BytesIO(); d.save(b)
            cid = c.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""},
                         files=[("files", ("Panel.docx", b.getvalue(), "application/octet-stream"))]).json()[0]["id"]
            for _ in range(50):
                if c.get(f"/api/candidates/{cid}").json().get("email"): break
                time.sleep(.1)
        con = sqlite3.connect(f"{tmp}/db"); ids = dict(con.execute("SELECT username, id FROM users")); con.close()
        when = datetime.now(timezone.utc) + timedelta(hours=4, days=3)
        while when.weekday() > 4:
            when += timedelta(days=1)
        local = when.replace(hour=11, minute=0).strftime("%Y-%m-%dT%H:%M")
        with sync_playwright() as pwr:
            br = pwr.chromium.launch(executable_path=chrome)
            page = br.new_page(viewport={"width": 1440, "height": 1000})
            page.goto(base + "/"); page.locator("#un").fill("admin"); page.locator("#pw").fill(pw); page.locator("#btnLogin").click()
            page.locator("#login").wait_for(state="hidden", timeout=15000)
            page.evaluate(f"(async()=>{{await loadVacancies({vid});setView('list');S.dtab='sched';await openDrawer({cid},false,'int')}})()")
            page.locator(".panelCb").first.wait_for(timeout=10000)
            labels = page.locator("#drawer label:has(.panelCb)").all_inner_texts()
            check("Müsahibəçi seçimi: admin (siz), hr2, hr3 görünür", any("(siz)" in l for l in labels) and any("hr2" in l for l in labels) and any("hr3" in l for l in labels), str(labels))
            check("İzah: ümumi şirkət təqvimi qeyd olunur", "ümumi şirkət təqviminə" in page.locator("#drawer").inner_text())
            page.locator(f".panelCb[value='{ids['hr2']}']").check()
            page.locator(f".panelCb[value='{ids['hr3']}']").check()
            page.locator("#sl0").fill(local)
            page.get_by_role("button", name="Bir vaxt təklif et və link yarat").click()
            page.get_by_text("Müsahibəçi:").first.wait_for(timeout=10000)
            con = sqlite3.connect(f"{tmp}/db")
            panel = sorted(r[0] for r in con.execute("SELECT u.username FROM schedule_interviewers si JOIN users u ON u.id=si.user_id"))
            con.close()
            check("Panel bazada: hr2 + hr3", panel == ["hr2", "hr3"], str(panel))
            page.evaluate(f"(async()=>{{S.dtab='sched';await openDrawer({cid},true,'int')}})()")
            page.get_by_text("Müsahibəçi: hr2, hr3").wait_for(timeout=10000)
            check("Vaxt və status: 'Müsahibəçi: hr2, hr3'", True)
            if shots: page.screenshot(path=f"{shots}/r53-panel.png")
            page.evaluate("closeDrawer();setView('interviews')")
            page.get_by_text("Müsahibəçi: hr2, hr3").first.wait_for(timeout=10000)
            check("Müsahibələr səhifəsində müsahibəçilər görünür", True)
            page.evaluate("openAccount&&openAccount()")
            page.get_by_text("Ümumi şirkət təqvimi aktivdir").wait_for(timeout=10000)
            check("Hesabım: ümumi təqvim qeydi və 'hələ qoşulmayıb' xəbərdarlığı", "hələ qoşulmayıb" in page.locator("#calBox").inner_text())
            if shots: page.screenshot(path=f"{shots}/r53-hesabim.png")
            br.close()
    finally:
        p.terminate(); p.wait(10)
    print("R53_PANEL_BROWSER=" + ("PASSED" if ok else "FAILED"))
    sys.exit(0 if ok else 1)
