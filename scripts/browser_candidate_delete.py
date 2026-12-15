"""R3/R5.1 brauzer reqressiyası: razılıqsız (manual_review) namizəd, silmə, Səbət və dəvət kilidi.
Yoxlayır: email CV-dən lokal yazılır; "Namizədi sil (Səbətə)" düyməsi 1440 və 390 enində görünür; silmə Səbətə atır;
toplu silmə; Səbət: seçilənləri bərpa et, hamısını həmişəlik sil; avtomatik dəvətdən sonra vaxt sahəsi dolu və kilidlidir.
İstifadə: python scripts/browser_candidate_delete.py <cv-ats-final qovluğu> <chromium/chrome yolu>
Birdəfəlik lokal SQLite və uvicorn; real məlumat və xarici xidmət istifadə edilmir."""
import io, os, secrets, socket, subprocess, sys, tempfile, time
import httpx, docx
from playwright.sync_api import sync_playwright
root = sys.argv[1]; chrome = sys.argv[2]
with tempfile.TemporaryDirectory() as tmp:
    pw = secrets.token_urlsafe(20)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    env.update(PYTHONPATH=root, DB_PATH=f"{tmp}/db", UPLOAD_DIR=f"{tmp}/up", BACKUP_DIR=f"{tmp}/bk", BACKUP_ENABLED="0",
               COOKIE_SECURE="0", ADMIN_PASSWORD=pw, SECRET_KEY=secrets.token_hex(32), PYTHON_DOTENV_DISABLED="1",
               CHECK_INTERVIEW_CALENDAR="0", AUTO_PLAN="0", AUTO_SLOT_LEAD_HOURS="0")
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
            crit = {"must_have": [], "scored": [{"name": "Python", "description": "", "weight": 100}]}
            vid = c.post("/api/vacancies", json={"title": "Silmə testi", "description": "", "criteria": crit}).json()["id"]
            d = docx.Document(); d.add_paragraph("Sintetik Namizəd delete.test@example.org " + "x" * 120); b = io.BytesIO(); d.save(b)
            cid = c.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""},
                         files=[("files", ("Sinaq_Namized.docx", b.getvalue(), "application/octet-stream"))]).json()[0]["id"]
            for _ in range(50):
                cand = c.get(f"/api/candidates/{cid}").json()
                if cand.get("email"): break
                time.sleep(.1)
            print("STATUS", cand["status"], "EMAIL_SET", bool(cand.get("email")))
            bulk = []
            for i in range(3):
                d = docx.Document(); d.add_paragraph(f"Toplu {i} bulk{i}@example.org " + "z" * 120); b = io.BytesIO(); d.save(b)
                bulk.append(c.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""},
                                   files=[("files", (f"Toplu_{i}.docx", b.getvalue(), "application/octet-stream"))]).json()[0]["id"])
        with sync_playwright() as pwr:
            br = pwr.chromium.launch(executable_path=chrome)
            for width in (1440, 390):
                page = br.new_page(viewport={"width": width, "height": 900})
                page.goto(base + "/"); page.locator("#un").fill("admin"); page.locator("#pw").fill(pw); page.locator("#btnLogin").click()
                page.locator("#login").wait_for(state="hidden", timeout=15000)
                page.evaluate(f"openDrawer({cid})")
                btn = page.get_by_role("button", name="Namizədi sil (Səbətə)")
                btn.wait_for(timeout=10000)
                print(f"DELETE_BUTTON_VISIBLE_{width}=OK")
                if width == 390:
                    page.once("dialog", lambda dlg: dlg.accept())
                    btn.click()
                    for _ in range(50):
                        r = page.request.get(f"{base}/api/candidates/{cid}")
                        if r.status == 404: break
                        time.sleep(.1)
                    print("CANDIDATE_DELETED=" + ("OK" if r.status == 404 else f"FAIL {r.status}"))
                page.close()
            # Toplu silmə: siyahıda iki namizədin xanasını işarələ -> "Seçilənləri sil (2)"
            page = br.new_page(viewport={"width": 1440, "height": 900})
            page.goto(base + "/"); page.locator("#un").fill("admin"); page.locator("#pw").fill(pw); page.locator("#btnLogin").click()
            page.locator("#login").wait_for(state="hidden", timeout=15000)
            page.evaluate(f"(async()=>{{await loadVacancies({vid});setView('list')}})()")
            page.locator("#rows input[type=checkbox]").nth(2).wait_for(timeout=10000)  # CSP: wait_for_function (eval) qadağandır
            btn = page.locator("#btnBulkDelete")
            assert btn.is_disabled(), "button must be disabled with empty selection"
            page.locator(f"#rows input[onchange='toggleSel({bulk[0]},this.checked)']").check()
            page.locator(f"#rows input[onchange='toggleSel({bulk[1]},this.checked)']").check()
            assert btn.inner_text().strip() == "Seçilənləri Səbətə at (2)", btn.inner_text()
            page.once("dialog", lambda dlg: dlg.accept())
            btn.click()
            for _ in range(100):
                if page.locator("#rows input[type=checkbox]").count() == 1:
                    break
                time.sleep(.1)
            gone = [page.request.get(f"{base}/api/candidates/{x}").status for x in bulk]
            print("BULK_DELETE=" + ("OK" if gone == [404, 404, 200] else f"FAIL {gone}"))
            # Səbət
            page.evaluate("setView('trash')")
            page.locator("#view-trash tbody tr").nth(2).wait_for(timeout=10000)
            rows = page.locator("#view-trash tbody tr").count()
            hdr = page.locator("#view-trash").inner_text()
            ok_ui = rows == 3 and all(t in hdr for t in ("Hamısını bərpa et (3)", "Hamısını həmişəlik sil (3)", "Seçilənləri bərpa et (0)", "Seçilənləri həmişəlik sil (0)"))
            print("TRASH_LIST=" + ("OK" if ok_ui else f"FAIL rows={rows}"))
            page.locator(f"#view-trash tbody input[onchange='trashSel({page.evaluate('S.trashItems.find(i=>i.candidate_id==' + str(bulk[0]) + ').id')},this.checked)']").check()
            page.get_by_role("button", name="Seçilənləri bərpa et (1)").wait_for(timeout=5000)
            page.once("dialog", lambda dlg: dlg.accept())
            page.get_by_role("button", name="Seçilənləri bərpa et (1)").click()
            for _ in range(50):
                if page.locator("#view-trash tbody tr").count() == 2: break
                page.wait_for_timeout(100)
            back = page.request.get(f"{base}/api/candidates/{bulk[0]}").status
            print("TRASH_RESTORE_SELECTED=" + ("OK" if back == 200 and page.locator("#view-trash tbody tr").count() == 2 else f"FAIL {back}"))
            if len(sys.argv) > 3: page.screenshot(path=f"{sys.argv[3]}/r51-sebet.png")
            page.once("dialog", lambda dlg: dlg.accept())
            page.get_by_role("button", name="Hamısını həmişəlik sil (2)").click()
            page.get_by_text("Səbət boşdur.").wait_for(timeout=10000)
            print("TRASH_PURGE_ALL=OK")
            # Dəvət kilidi: avtomatik vaxt seçiləndən sonra sahə dolu və kilidli, yenidən göndərmək yoxdur
            page.evaluate(f"(async()=>{{await loadVacancies({vid});setView('list');S.dtab='sched';await openDrawer({bulk[2]},false,'int')}})()")
            auto = page.get_by_role("button", name="Avtomatik boş vaxt seç və dəvət göndər")
            auto.wait_for(timeout=10000)
            auto.click()
            page.get_by_role("button", name="Dəvət artıq göndərilib").wait_for(timeout=15000)
            sl = page.locator("#sl0")
            locked = sl.is_disabled() and len(sl.input_value()) == 16 and page.get_by_role("button", name="Avtomatik boş vaxt seç və dəvət göndər").count() == 0
            print("INVITE_LOCKED_AFTER_AUTO=" + ("OK" if locked else f"FAIL value={sl.input_value()!r}"))
            if len(sys.argv) > 3: page.screenshot(path=f"{sys.argv[3]}/r51-devet-kilid.png")
            page.close()
            br.close()
    finally:
        p.terminate(); p.wait(10)
