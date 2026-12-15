"""R3 interfeys reqressiyası (lokal uvicorn + Chrome, sintetik məlumat).
Yoxlayır: Menyu yazısı, Namizədlər siyahısı (Müsahibə/Keçmədi, sıralama, filtr, izah), namizəd pəncərəsinin tabları (CV/Qeydlər/Təsdiq yoxdur),
Müsahibələr səhifəsi (bir sətir, nəticə sütunu, yalnız müsahibə tabları), Scorecard qeydləri, Suallar bal/şərh, Nəticə tabı, Arxiv tabı,
namizəd səhifəsi (təsdiqdən sonra dəyişmək yoxdur; "Uyğun deyil — başqa vaxt" paneli və qeyd; son təklif).
İstifadə: python scripts/browser_r3_ui.py <cv-ats-final> <chrome> [screenshot_dir]"""
import io, json, os, secrets, socket, sqlite3, subprocess, sys, tempfile, time
from datetime import datetime, timedelta, timezone
import httpx, docx
from playwright.sync_api import sync_playwright

root, chrome = sys.argv[1], sys.argv[2]
shots = sys.argv[3] if len(sys.argv) > 3 else None
results = []


def check(name, ok, detail=""):
    results.append(bool(ok)); print(("OK   " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""), flush=True)


def workday(days, hour):
    d = datetime.now(timezone.utc) + timedelta(hours=4, days=days)
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d.replace(hour=hour, minute=0, second=0, microsecond=0)


def analysis(total, decision):
    return {"summary": f"Sintetik analiz ({total})", "decision_reason": "Test", "confidence": "high", "flags": [],
            "must_have": [{"name": "Python", "met": decision != "reject", "evidence": "CV"}],
            "scores": [{"name": "Python", "score": total, "max": 100, "reason": "test"}], "total": total, "decision": decision}


with tempfile.TemporaryDirectory() as tmp:
    pw = secrets.token_urlsafe(20)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    env.update(PYTHONPATH=root, DB_PATH=f"{tmp}/db", UPLOAD_DIR=f"{tmp}/up", BACKUP_DIR=f"{tmp}/bk", BACKUP_ENABLED="0",
               COOKIE_SECURE="0", ADMIN_PASSWORD=pw, SECRET_KEY=secrets.token_hex(32), PYTHON_DOTENV_DISABLED="1",
               AUTO_RESCHEDULE="1", AUTO_NOTE_PLACEMENT="0", CHECK_INTERVIEW_CALENDAR="0", AUTO_INTERVIEW_MAIL="0")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    base = f"http://127.0.0.1:{port}"; env["PUBLIC_BASE_URL"] = base
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port), "--host", "127.0.0.1"], env=env, cwd=root,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                if httpx.get(base + "/healthz", trust_env=False).is_success: break
            except httpx.HTTPError: pass
            time.sleep(.1)
        c = httpx.Client(base_url=base, trust_env=False)
        c.post("/api/login", json={"username": "admin", "password": pw}).raise_for_status()
        crit = {"must_have": [{"name": "Python bilgisi", "description": "Python"}], "scored": [{"name": "Python", "description": "", "weight": 100}]}
        vid = c.post("/api/vacancies", json={"title": "Python Developer", "description": "", "criteria": crit}).json()["id"]
        vid2 = c.post("/api/vacancies", json={"title": "Köhnə vakansiya", "description": "", "criteria": crit}).json()["id"]
        ids = {}
        for key, nm in (("strong", "Aysel Güclü"), ("weak", "Orxan Zəif"), ("mid", "Nigar Orta")):
            d = docx.Document(); d.add_paragraph(f"{nm} {key}@example.org " + "x" * 120); b = io.BytesIO(); d.save(b)
            ids[key] = c.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""},
                              files=[("files", (f"{key}.docx", b.getvalue(), "application/octet-stream"))]).json()[0]["id"]
        time.sleep(1)
        con = sqlite3.connect(f"{tmp}/db")
        for key, (tot, dec, stage) in {"strong": (88, "shortlist", "Interview"), "weak": (31, "reject", "New"), "mid": (64, "review", "Interview")}.items():
            con.execute("UPDATE candidates SET name=?, email=?, analysis_json=?, total=?, decision=?, stage=?, status='done' WHERE id=?",
                        ({"strong": "Aysel Güclü", "weak": "Orxan Zəif", "mid": "Nigar Orta"}[key], f"{key}@example.org",
                         json.dumps(analysis(tot, dec)), tot, dec, stage, ids[key]))
        con.commit(); con.close()
        # Aysel: dəvət -> namizəd təsdiqlədi; Nigar: dəvət açıqdır
        r = c.post(f"/api/candidates/{ids['strong']}/schedule", json={"slots": [workday(3, 10).strftime("%Y-%m-%dT%H:%M")], "lang": "az"}).json()
        tok_strong = r["link"].split("token=")[1]
        httpx.post(f"{base}/api/public/schedule/{tok_strong}/respond", json={"response": "yes"}, trust_env=False).raise_for_status()
        r = c.post(f"/api/candidates/{ids['mid']}/schedule", json={"slots": [workday(4, 11).strftime("%Y-%m-%dT%H:%M")], "lang": "az"}).json()
        tok_mid = r["link"].split("token=")[1]

        with sync_playwright() as pwr:
            br = pwr.chromium.launch(executable_path=chrome)
            page = br.new_page(viewport={"width": 1440, "height": 1000})
            errs = []; page.on("pageerror", lambda e: errs.append(str(e)))
            page.goto(base + "/"); page.locator("#un").fill("admin"); page.locator("#pw").fill(pw); page.locator("#btnLogin").click()
            page.locator("#login").wait_for(state="hidden", timeout=15000)
            page.evaluate("side9(false)")
            check("Menyu açıq: yalnız ☰ işarəsi", page.locator("#sideToggleText").is_hidden() and "☰" in page.locator("#sideToggle").inner_text())
            page.evaluate("side9(true)")
            check("Menyu bağlı: '☰ Menyu' yazısı", page.locator("#sideToggleText").is_visible())
            page.evaluate("side9(false)")
            page.evaluate(f"(async()=>{{await loadVacancies({vid});setView('list')}})()")
            page.locator("#rows tr").nth(2).wait_for(timeout=10000)
            rows = page.locator("#rows tr")
            names = [rows.nth(i).locator("td.who b").inner_text() for i in range(rows.count())]
            labels = [rows.nth(i).locator("td").nth(4).inner_text().strip().split("\n")[0] for i in range(rows.count())]
            check("Siyahı: Keçmədi sonda", names[-1] == "Orxan Zəif", str(names))
            sel_vals = [rows.nth(i).locator("select.stg").input_value() for i in range(rows.count())]
            check("Siyahı: Müsahibə / Keçmədi seçimi (Yeni yazılmır)", sel_vals == ["Interview", "Interview", "New"] and "Yeni" not in page.locator("#rows").inner_text(), str(sel_vals))
            check("Siyahı: izah mətni", "Namizədin adına klikləyin" in page.locator("#view-list .hint").inner_text())
            page.locator("#fStage").select_option("no")
            page.wait_for_timeout(300)
            check("Filtr: Keçmədi", page.locator("#rows tr").count() == 1 and "Orxan" in page.locator("#rows").inner_text())
            page.locator("#fStage").select_option("")
            if shots: page.screenshot(path=f"{shots}/1-namizedler.png")
            # namizəd pəncərəsi (Namizədlər rejimi)
            page.locator("#rows td.who b", has_text="Aysel Güclü").click()
            page.locator("#drawer .tabs").wait_for(timeout=10000)
            tabs = page.locator("#drawer .tabs button").all_inner_texts()
            want = ["Baxış", "Vaxt və status", "Email", "Əlavə sənədlər", "Referanslar", "Tarixçə"]
            check("Namizəd pəncərəsi: Scorecard/Suallar/Nəticə/CV/Qeydlər/Təsdiq yoxdur", [t.split(" (")[0] for t in tabs] == want, str(tabs))
            page.locator("#drawer .tabs button", has_text="Vaxt və status").click()
            check("Vaxt və status: təsdiqlənib, yeni vaxt forması yoxdur", "Təsdiqlənib" in page.locator("#drawer").inner_text() and page.locator("#sl0").count() == 0)
            page.locator("#drawer .tabs button", has_text="Email").click()
            btns = page.locator("#drawer .dbody button").all_inner_texts()
            check("Namizəd pəncərəsi Email: Təklif/Rədd düymələri yoxdur", "Təklif" not in btns and "Rədd cavabı" not in btns and "Müsahibəyə dəvət" in btns, str(btns))
            page.locator("#drawer .tabs button", has_text="Əlavə sənədlər").click()
            check("Əlavə sənədlər: portal izahı", "hər məktubun sonunda" in page.locator("#drawer").inner_text())
            page.evaluate("closeDrawer()")
            # Lövhə: Shortlist sütunu yoxdur
            page.evaluate("setView('board')")
            page.locator("#board .col").first.wait_for(timeout=10000)
            cols = [h.split("\n")[0] for h in page.locator("#board .col h4").all_inner_texts()]
            check("Lövhə: Shortlist sütunu yoxdur", "Shortlist" not in cols and "Müsahibə" in cols, str(cols))
            if shots: page.screenshot(path=f"{shots}/1b-lovhe.png")
            # Müsahibələr
            page.evaluate("setView('interviews')")
            page.locator("#view-interviews table").wait_for(timeout=10000)
            body = page.locator("#view-interviews tbody").inner_text()
            check("Müsahibələr: hər namizəd bir dəfə", body.count("Aysel Güclü") == 1 and body.count("Nigar Orta") == 1, body[:300])
            check("Müsahibələr: Nəticə sütunu", "Nəticə" in page.locator("#view-interviews thead").inner_text())
            check("Müsahibələr: 'Namizədin qeydi' sütunu və izahı", "Namizədin qeydi" in page.locator("#view-interviews thead").inner_text() and "Namizədin qeydi\"" in page.locator("#view-interviews").inner_text().replace("”", "\"").replace("“", "\""))
            if shots: page.screenshot(path=f"{shots}/5-musahibeler.png")
            page.locator("#view-interviews tbody button", has_text="Aysel Güclü").click()
            page.locator("#drawer .tabs").wait_for(timeout=10000)
            tabs = [t.split(" (")[0] for t in page.locator("#drawer .tabs button").all_inner_texts()]
            check("Müsahibə pəncərəsi: müsahibə tabları + Email", tabs == ["Vaxt və status", "Scorecard", "Suallar", "Nəticə", "Email", "Təsdiq"], str(tabs))
            page.locator("#drawer .tabs button", has_text="Scorecard").click()
            page.locator("#scoreForm select[data-crit]").first.select_option("4")
            page.locator("#scoreForm textarea[data-note]").first.fill("Layihə nümunələri konkret idi")
            page.locator("#scRec").select_option("yes"); page.locator("#scCom").fill("Ümumi: güclü namizəd")
            page.get_by_role("button", name="Qiymətimi təqdim et").click()
            page.get_by_role("button", name="Qiymətimi yenilə").wait_for(timeout=10000)
            check("Scorecard: meyar qeydi saxlanıldı", page.locator("#scoreForm textarea[data-note]").first.input_value() == "Layihə nümunələri konkret idi")
            if shots: page.screenshot(path=f"{shots}/2-scorecard.png")
            page.locator("#drawer .tabs button", has_text="Suallar").click()
            page.get_by_role("button", name="+ Sual").click()
            q = page.locator(".q9").last
            q.locator(".qtext9").fill("Python-da generator nədir?"); q.locator(".qa9").fill("yield ilə tənbəl iterator")
            q.locator(".qc9").fill("Düzgün, nümunə ilə"); q.locator(".qs9").fill("90")
            page.get_by_role("button", name="Sualları saxla").click()
            page.wait_for_timeout(800)
            check("Suallar: şərh və bal saxlanıldı", page.locator(".q9 .qc9").last.input_value() == "Düzgün, nümunə ilə" and page.locator(".q9 .qs9").last.input_value() == "90")
            if shots: page.screenshot(path=f"{shots}/3-suallar.png")
            page.locator("#drawer .tabs button", has_text="Nəticə").click()
            txt = page.locator("#drawer").inner_text()
            check("Nəticə: scorecard 80 + suallar 90 → ümumi 85", "80 / 100" in txt and "90 / 100" in txt and "85 / 100" in txt, txt[:300])
            if shots: page.screenshot(path=f"{shots}/4-netice.png")
            page.locator("#drawer .tabs button", has_text="Email").click()
            btns = page.locator("#drawer .dbody button").all_inner_texts()
            check("Müsahibə pəncərəsi Email: Təklif və Rədd cavabı buradan", "Təklif" in btns and "Rədd cavabı" in btns, str(btns))
            stage_opts = page.locator("#drawer .dh select.stg option").all_inner_texts()
            check("Mərhələ: Qəbul etdi var", "Qəbul etdi" in stage_opts and "Shortlist" not in stage_opts, str(stage_opts))
            page.locator("#drawer .tabs button", has_text="Təsdiq").click()
            appr_txt = page.locator("#drawer").inner_text()
            check("Təsdiq: shortlist yoxdur", "Shortlist" not in appr_txt)
            if shots: page.screenshot(path=f"{shots}/6-musahibe-penceresi.png")
            page.evaluate("closeDrawer()")
            # Arxiv
            page.evaluate(f"(async()=>{{await loadVacancies({vid2});setView('dash')}})()")
            page.wait_for_timeout(500)
            page.once("dialog", lambda d: d.accept())
            page.locator("#btnArchive").click()
            page.locator("#view-archive table").wait_for(timeout=10000)
            opts = page.locator("#vacSelect option").all_inner_texts()
            check("Arxiv: vakansiya Arxiv tabındadır, siyahıda yoxdur", "Köhnə vakansiya" in page.locator("#view-archive").inner_text() and not any("Köhnə" in o for o in opts), str(opts))
            if shots: page.screenshot(path=f"{shots}/7-arxiv.png")
            check("Səhifədə JS xətası yoxdur", not errs, str(errs[:2]))
            page.close()
            # namizəd səhifəsi
            cp = br.new_page(viewport={"width": 390, "height": 900})
            cp.goto(f"{base}/schedule.html?token={tok_strong}")
            cp.locator("#booked").wait_for(timeout=10000)
            check("Təsdiqdən sonra dəyişmək/imtina düyməsi yoxdur", cp.get_by_role("button").count() == 0, str(cp.get_by_role("button").all_inner_texts()))
            if shots: cp.screenshot(path=f"{shots}/8-namized-tesdiqlenib.png")
            cp.goto(f"{base}/schedule.html?token={tok_mid}")
            cp.locator("#no").wait_for(timeout=10000)
            check("Açıq dəvət: 'Uyğun deyil — başqa vaxt'", "başqa vaxt" in cp.locator("#no").inner_text() and cp.locator("#finalNote").is_hidden())
            cp.locator("#no").click()
            check("Panel: yalnız boş vaxt qeydi (dəqiq vaxt seçicisi yoxdur)", cp.locator("input[type=datetime-local]").count() == 0 and cp.locator("#rsNote").is_visible())
            cp.locator("#rsNote").fill("Çərşənbə axşamı 14:00-dan sonra boşam")
            if shots: cp.screenshot(path=f"{shots}/9-namized-basqa-vaxt.png")
            cp.once("dialog", lambda d: d.accept())
            cp.locator("#rsSend").click()
            cp.locator("#declined").wait_for(timeout=10000)
            check("Qeyd göndərildi: HR son vaxtı təklif edəcək", "son müsahibə vaxtını" in cp.locator("#declined").inner_text())
            r = c.post(f"/api/candidates/{ids['mid']}/schedule", json={"slots": [workday(5, 15).strftime("%Y-%m-%dT%H:%M")], "lang": "az"}).json()
            cp.goto(f"{base}/schedule.html?token={r['link'].split('token=')[1]}")
            cp.locator("#finalNote").wait_for(timeout=10000)
            check("Son təklif: yalnız Uyğundur / Uyğun deyil", cp.locator("#finalNote").is_visible() and "başqa vaxt" not in cp.locator("#no").inner_text())
            if shots: cp.screenshot(path=f"{shots}/10-namized-son-teklif.png")
            br.close()
    finally:
        p.terminate(); p.wait(10)
    ok = all(results)
    print(f"R3_UI_BROWSER={'PASSED' if ok else 'FAILED'} ({sum(results)}/{len(results)})")
    sys.exit(0 if ok else 1)
