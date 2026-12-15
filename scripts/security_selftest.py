"""Daxili təhlükəsizlik özünü-sınağı (lokal uvicorn + Chrome, sintetik məlumat, müvəqqəti baza).

DİQQƏT: bu, müstəqil penetrasiya testi DEYİL. Kodu yazan tərəfin öz avtomatlaşdırılmış yoxlamasıdır.
Production-a və staging-ə qoşulmur; yalnız 127.0.0.1-də müvəqqəti server qaldırır.

Yoxlanılır:
  A. Avtorizasiya matrisi: bütün /api marşrutları — anonim (401), viewer dəyişdirici sorğular (403), HR → admin bölmələri (403)
  B. Public token-lər (IDOR): təsadüfi/başqa token ilə namizəd, müsahibə, təklif, portal məlumatı açılmır
  C. CSRF: başqa saytın Origin başlığı ilə dəyişdirici sorğu 403; cookie HttpOnly + SameSite=Lax
  D. Təhlükəsizlik başlıqları (CSP, X-Frame-Options, nosniff, Referrer-Policy) və şəxsi səhifələrdə no-store
  E. Giriş cəhdləri limiti (brute force → 429)
  F. Fayl yükləmə: ad dəyişdirilmiş .exe, dəstəklənməyən format, yol keçidi (../), DOCX "zip bomb", ZIP içində yol keçidi
  G. SQL injection fuzz: sorğu parametrləri və yol parametrləri — 500 yoxdur, cədvəllər yerindədir
  H. Saxlanılan XSS: namizəd adı, vakansiya adı, namizədin (public) boş vaxt qeydi HR interfeysində icra olunmur
  I. Yol keçidi: statik fayllar və backup yükləmə
İstifadə: python scripts/security_selftest.py <cv-ats-final> <chrome>
Nəticə: SECURITY_SELFTEST=PASSED (n/n) və ya FAILED
"""
import io
import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timedelta, timezone

import docx
import httpx

root, chrome = sys.argv[1], sys.argv[2]
results: list[bool] = []
XSS = '<img src=x onerror="window.__xss=(window.__xss||0)+1">'


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("OK   " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""), flush=True)


def docx_bytes(text):
    d = docx.Document()
    d.add_paragraph(text)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def docx_bomb(expanded_mb=300):
    """Düzgün DOCX strukturu, amma document.xml açılanda yüzlərlə MB olur (sıxılmış ~0.3 MB)."""
    base = zipfile.ZipFile(io.BytesIO(docx_bytes("bomb")))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for info in base.infolist():
            data = base.read(info.filename)
            if info.filename == "word/document.xml":
                head, tail = data.split(b"<w:body>")
                pad = b" " * (expanded_mb * 1024 * 1024)
                data = head + b"<w:body>" + pad + tail
            z.writestr(info.filename, data)
    return out.getvalue()


def workday(days, hour):
    d = datetime.now(timezone.utc) + timedelta(hours=4, days=days)
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d.replace(hour=hour, minute=0, second=0, microsecond=0)


def sub_params(path):
    return re.sub(r"\{[^}]+\}", "1", path)


with tempfile.TemporaryDirectory() as tmp:
    pw = secrets.token_urlsafe(20)
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    env.update(PYTHONPATH=root, DB_PATH=f"{tmp}/db", UPLOAD_DIR=f"{tmp}/up", BACKUP_DIR=f"{tmp}/bk", BACKUP_ENABLED="0",
               COOKIE_SECURE="0", ADMIN_PASSWORD=pw, SECRET_KEY=secrets.token_hex(32), PYTHON_DOTENV_DISABLED="1",
               AUTO_RESCHEDULE="1", AUTO_NOTE_PLACEMENT="0", CHECK_INTERVIEW_CALENDAR="0", AUTO_INTERVIEW_MAIL="0", AUTO_PLAN="0")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    base = f"http://127.0.0.1:{port}"
    env["PUBLIC_BASE_URL"] = base
    log = open(f"{tmp}/server.log", "w")
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port), "--host", "127.0.0.1"], env=env, cwd=root,
                         stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(150):
            try:
                if httpx.get(base + "/healthz", trust_env=False).is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.1)
        admin = httpx.Client(base_url=base, trust_env=False, timeout=60)
        r = admin.post("/api/login", json={"username": "admin", "password": pw})
        r.raise_for_status()
        sc = r.headers.get("set-cookie", "")
        check("C. Sessiya cookie-si HttpOnly və SameSite=Lax", "httponly" in sc.lower() and "samesite=lax" in sc.lower(), sc[:120])

        # istifadəçilər
        users = {}
        for name, role in (("sec_hr", "hr"), ("sec_viewer", "viewer")):
            upw = "Sec-" + secrets.token_urlsafe(14) + "9a!"
            rr = admin.post("/api/users", json={"username": name, "password": upw, "role": role, "email": f"{name}@example.org"})
            check(f"Hazırlıq: {role} istifadəçisi yaradıldı", rr.status_code == 200, rr.text[:120])
            con = sqlite3.connect(f"{tmp}/db")   # sintetik hesab: email təsdiqi əl ilə qeyd olunur
            con.execute("UPDATE users SET email_verified=1, approval='approved', active=1 WHERE username=?", (name,))
            con.commit(); con.close()
            cl = httpx.Client(base_url=base, trust_env=False, timeout=60)
            lr = cl.post("/api/login", json={"username": name, "password": upw})
            check(f"Hazırlıq: {role} daxil oldu", lr.status_code == 200, lr.text[:120])
            users[role] = cl

        crit = {"must_have": [{"name": "Python bilgisi", "description": "Python"}], "scored": [{"name": "Python", "description": "", "weight": 100}]}
        rr = admin.post("/api/vacancies", json={"title": "Sec " + XSS, "description": XSS, "criteria": crit})
        assert rr.status_code == 200, rr.text
        vid = rr.json()["id"]
        up = admin.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""},
                        files=[("files", ("../../../../tmp/evil.docx", docx_bytes("Test Namizəd test@example.org " + "x" * 120), "application/octet-stream"))]).json()
        cid = up[0]["id"]
        time.sleep(1.5)
        con = sqlite3.connect(f"{tmp}/db")
        con.execute("UPDATE candidates SET name=?, email='test@example.org', stage='Interview', status='done' WHERE id=?", (XSS, cid))
        con.commit()
        row = con.execute("SELECT stored_path FROM candidates WHERE id=?", (cid,)).fetchone()
        con.close()
        fp = row[0] if row else ""
        check("F. Yol keçidi adı (../../) faylı yükləmə qovluğundan kənara çıxarmır",
              fp and os.path.realpath(fp).startswith(os.path.realpath(f"{tmp}/up")) and ".." not in fp, fp)

        # ---------------- A. Avtorizasiya matrisi
        sys.path.insert(0, root)
        os.environ.update(env)
        import main as app_main  # noqa: E402  (yalnız marşrut siyahısı üçün; server ayrıca prosesdir)
        open_paths = {"/api/login", "/api/auth-status", "/api/logout", "/api/sso/google/start", "/api/sso/google/callback",
                      "/api/sso/microsoft/start", "/api/sso/microsoft/callback", "/api/password-reset/request",
                      "/api/password-reset/info", "/api/password-reset/confirm", "/api/verify/info", "/api/verify/confirm",
                      "/api/verify/resend", "/api/confirm/info", "/api/confirm/apply"}
        def walk(rs):  # FastAPI daxil edilmiş routerləri (_IncludedRouter) açır
            for rt in rs:
                if hasattr(rt, "original_router"):
                    yield from walk(rt.original_router.routes)
                else:
                    for meth in sorted(getattr(rt, "methods", None) or []):
                        yield meth, getattr(rt, "path", "")
        routes = sorted({(m, pth) for m, pth in walk(app_main.app.routes) if m not in ("HEAD", "OPTIONS") and pth.startswith("/api/")})
        check(f"Hazırlıq: marşrut siyahısı tam oxundu ({len(routes)} /api marşrutu)", len(routes) > 100, str(len(routes)))
        private = [(m, pth) for m, pth in routes if not pth.startswith("/api/public/") and pth not in open_paths]
        anon = httpx.Client(base_url=base, trust_env=False, timeout=30)
        bad = []
        for meth, pth in private:
            rr = anon.request(meth, sub_params(pth), json={} if meth != "GET" else None)
            if rr.status_code != 401:
                bad.append(f"{meth} {pth}={rr.status_code}")
        check(f"A. Anonim istifadəçi {len(private)} qorunan marşrutun heç birinə girə bilmir (401)", not bad, "; ".join(bad[:10]))

        viewer_ok = re.compile(r"^/api/(me(/.*)?|approvals/.*|candidates/\{[^}]+\}/scorecard)$")
        mutating = [(m, pth) for m, pth in private if m in ("POST", "PUT", "PATCH", "DELETE") and not viewer_ok.match(pth) and pth != "/api/logout"]
        bad = []
        for meth, pth in mutating:
            rr = users["viewer"].request(meth, sub_params(pth), json={})
            if rr.status_code != 403:
                bad.append(f"{meth} {pth}={rr.status_code}")
        check(f"A. Viewer (yalnız baxış) {len(mutating)} dəyişdirici marşrutun heç birini icra edə bilmir (403)", not bad, "; ".join(bad[:10]))

        admin_only = [(m, pth) for m, pth in private if re.match(r"^/api/(users|activity|backup|admin/)", pth)]
        bad = []
        for meth, pth in admin_only:
            rr = users["hr"].request(meth, sub_params(pth), json={} if meth != "GET" else None)
            if rr.status_code != 403:
                bad.append(f"{meth} {pth}={rr.status_code}")
        check(f"A. HR {len(admin_only)} admin marşrutuna girə bilmir (403)", not bad, "; ".join(bad[:10]))
        rr = users["hr"].post("/api/users", json={"username": "x_escalate", "password": "Aa1!" + "x" * 12, "role": "admin"})
        check("A. HR özünə/başqasına admin hesabı yarada bilmir", rr.status_code == 403, str(rr.status_code))

        # ---------------- B. Public token-lər
        sched = admin.post(f"/api/candidates/{cid}/schedule", json={"slots": [workday(3, 10).strftime("%Y-%m-%dT%H:%M")], "lang": "az"}).json()
        token = sched["link"].split("token=")[1]
        check("B. Müsahibə token-i kifayət qədər uzundur (≥ 32 simvol)", len(token) >= 32, str(len(token)))
        bad = []
        for pth in ("/api/public/schedule/{t}", "/api/public/offer/{t}", "/api/public/status/{t}", "/api/public/portal/{t}"):
            for t in (secrets.token_urlsafe(24), token[:-1] + ("A" if token[-1] != "A" else "B"), "' OR '1'='1", "..%2F..%2Fetc%2Fpasswd"):
                rr = anon.get(pth.format(t=t))
                if rr.status_code < 400:
                    bad.append(f"{pth}:{rr.status_code}")
        check("B. Təsadüfi / dəyişdirilmiş / injection token-lərlə public məlumat açılmır", not bad, "; ".join(bad[:6]))
        j = anon.get(f"/api/public/schedule/{token}").json()
        leaked = [k for k in ("email", "phone", "candidate_id", "created_by_id", "cal_json") if k in j]
        check("B. Public müsahibə cavabında namizədin email/telefon/daxili ID-ləri yoxdur", not leaked, str(leaked))
        # namizədin public qeydi (XSS üçün sonra HR interfeysində yoxlanılır)
        rr = anon.post(f"/api/public/schedule/{token}/reschedule", json={"note": "Hər gün 14:00-dan sonra " + XSS})
        check("Hazırlıq: namizəd public formdan XSS mətnli qeyd göndərdi (qəbul olunur, amma icra olunmamalıdır)", rr.status_code == 200, rr.text[:120])

        # ---------------- C. CSRF
        rr = admin.post("/api/vacancies", json={"title": "csrf", "description": "", "criteria": crit}, headers={"Origin": "https://evil.example"})
        check("C. Başqa saytdan (Origin: evil.example) dəyişdirici sorğu rədd edilir (403)", rr.status_code == 403, str(rr.status_code))
        rr = admin.post("/api/vacancies", json={"title": "csrf2", "description": "", "criteria": crit}, headers={"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example"})
        check("C. Saxta X-Forwarded-Host ilə CSRF yoxlaması keçilmir", rr.status_code == 403, str(rr.status_code))

        # ---------------- D. Başlıqlar
        for path in ("/", "/api/auth-status", "/schedule.html", "/status.html"):
            h = anon.get(path).headers
            need = {"content-security-policy": "frame-ancestors", "x-frame-options": "SAMEORIGIN", "x-content-type-options": "nosniff", "referrer-policy": ""}
            miss = [k for k, v in need.items() if k not in h or v not in h[k]]
            check(f"D. Təhlükəsizlik başlıqları: {path}", not miss, str(miss))
        h = anon.get(f"/schedule.html?token={token}").headers
        check("D. Namizəd səhifəsi keşlənmir və referer göndərmir", h.get("cache-control") == "no-store" and h.get("referrer-policy") == "no-referrer")
        csp = anon.get("/").headers.get("content-security-policy", "")
        check("D. CSP xarici skript mənbəyinə icazə vermir", "script-src 'self'" in csp and "http" not in csp.split("script-src", 1)[1].split(";")[0])

        # ---------------- F. Yükləmə
        cases = {
            "evil.pdf": (b"MZ\x90\x00" + os.urandom(2000), "adı .pdf olan .exe"),
            "cv.html": (b"<html><script>alert(1)</script></html>", "dəstəklənməyən .html"),
            "cv.svg": (b"<svg onload=alert(1)>", "dəstəklənməyən .svg"),
            "cv.docx": (b"%PDF-1.4 not a docx", "adı .docx olan başqa fayl"),
        }
        for fname, (data, label) in cases.items():
            rr = admin.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""}, files=[("files", (fname, data, "application/octet-stream"))])
            res = rr.json()[0] if rr.status_code == 200 and isinstance(rr.json(), list) else {}
            check(f"F. Yükləmə rədd edilir: {label}", rr.status_code >= 400 or res.get("status") in ("skipped", "error", "rejected"), str(res or rr.status_code)[:140])
        t0 = time.time()
        rr = admin.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": ""}, files=[("files", ("bomb.docx", docx_bomb(), "application/octet-stream"))])
        alive = False
        for _ in range(100):
            time.sleep(.3)
            try:
                alive = p.poll() is None and httpx.get(base + "/healthz", trust_env=False, timeout=5).is_success
            except httpx.HTTPError:
                alive = False
            con = sqlite3.connect(f"{tmp}/db")
            st = con.execute("SELECT status, error FROM candidates WHERE filename='bomb.docx' ORDER BY id DESC LIMIT 1").fetchone()
            con.close()
            if st and st[0] not in ("queued", "processing"):
                break
        check("F. DOCX 'zip bomb' (300 MB açılan) serveri dayandırmır və emal olunmur",
              alive and st is not None and st[0] in ("error", "manual_review", "skipped") and time.time() - t0 < 30, f"alive={alive} status={st}")
        zb = io.BytesIO()
        with zipfile.ZipFile(zb, "w") as z:
            z.writestr("../../../../tmp/zipslip.docx", docx_bytes("zip slip " + "x" * 120))
            z.writestr("/etc/cron.d/evil.docx", docx_bytes("abs " + "x" * 120))
        rr = admin.post(f"/api/vacancies/{vid}/import-zip", data={"crossborder": ""}, files=[("file", ("cvs.zip", zb.getvalue(), "application/zip"))])
        check("F. ZIP içində yol keçidi (zip slip) fayl sisteminə yazmır", rr.status_code == 200 and not os.path.exists("/tmp/zipslip.docx")
              and not os.path.exists("/etc/cron.d/evil.docx"), rr.text[:140])

        # ---------------- G. SQL injection
        payloads = ["' OR '1'='1", "1; DROP TABLE candidates;--", "\" OR 1=1--", "%' UNION SELECT password_hash FROM users--"]
        def real(pth):
            return re.sub(r"\{(vid|vacancy_id)\}", str(vid), re.sub(r"\{(cid|candidate_id)\}", str(cid), pth))
        gets = [real(pth) for m, pth in private if m == "GET" and not pth.startswith("/api/backup/download") and "{" not in real(pth)]
        errors = []
        for pth in gets:
            for pl in payloads:
                rr = admin.get(pth, params={"q": pl, "search": pl, "sort": pl, "stage": pl, "status": pl, "days": pl})
                expected_off = rr.status_code == 503 and "aktiv deyil" in rr.text   # söndürülmüş funksiya (semantik axtarış)
                if (rr.status_code >= 500 and not expected_off) or re.search(r"scrypt\$[0-9a-f]{32}\$", rr.text):
                    errors.append(f"{pth}:{rr.status_code}")
        for pth in ("/api/candidates/1%20OR%201=1", "/api/vacancies/1;DROP%20TABLE%20vacancies/candidates", "/api/candidates/-1"):
            rr = admin.get(pth)
            if rr.status_code >= 500:
                errors.append(f"{pth}:{rr.status_code}")
        con = sqlite3.connect(f"{tmp}/db")
        tables_ok = all(con.execute("SELECT name FROM sqlite_master WHERE name=?", (t,)).fetchone() for t in ("candidates", "users", "vacancies"))
        con.close()
        check(f"G. SQL injection fuzz ({len(gets)} GET marşrutu × {len(payloads)} payload): 500 yoxdur, heş sızmır, cədvəllər yerindədir",
              not errors and tables_ok, "; ".join(errors[:8]))

        # ---------------- I. Yol keçidi
        bad = []
        for pth in ("/../main.py", "/static/../main.py", "/%2e%2e/main.py", "/..%2fmain.py", "/.env", "/ats.db", "/uploads/"):
            rr = anon.get(pth)
            if rr.status_code == 200 and ("import " in rr.text or "SECRET" in rr.text or "SQLite" in rr.text):
                bad.append(pth)
        check("I. Statik fayl yolu ilə mənbə kodu / .env / baza oxunmur", not bad, str(bad))
        bad = [n for n in ("../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", "....//....//etc/passwd")
               if admin.get("/api/backup/download/" + n).status_code == 200]
        check("I. Backup yükləmədə yol keçidi işləmir", not bad, str(bad))

        # ---------------- H. Saxlanılan XSS (real brauzer)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pwr:
            br = pwr.chromium.launch(executable_path=chrome)
            page = br.new_page(viewport={"width": 1440, "height": 1000})
            dialogs = []
            page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
            page.goto(base + "/")
            page.locator("#un").fill("admin"); page.locator("#pw").fill(pw); page.locator("#btnLogin").click()
            page.locator("#login").wait_for(state="hidden", timeout=15000)
            page.wait_for_timeout(800)
            for fn in (f"openVacancy({vid})", "renderInterviews9&&S&&(S.view='interviews',renderInterviews9())", f"openDrawer({cid},false,'int')",
                       f"openDrawer({cid},false,'cand')", "renderArchive&&renderArchive()"):
                try:
                    page.evaluate(f"(async()=>{{try{{await {fn}}}catch(e){{}}}})()")
                except Exception:  # noqa: BLE001
                    pass
                page.wait_for_timeout(700)
            html = page.content()
            fired = page.evaluate("window.__xss||0")
            shown = "&lt;img src=x" in html or "<img src=x onerror" not in html
            check("H. Namizəd adı / vakansiya adı / namizədin qeydindəki skript HR interfeysində icra olunmur",
                  fired == 0 and not dialogs, f"icra sayı={fired} dialog={dialogs}")
            check("H. Zərərli mətn ekranda mətn kimi (escape olunaraq) göstərilir", shown)
            cp = br.new_page()
            cp.goto(f"{base}/status.html?token=x")
            cp.wait_for_timeout(500)
            check("H. Namizəd portalı səhvi skript icra etmir", cp.evaluate("window.__xss||0") == 0)
            br.close()

        # ---------------- E. Brute force
        codes = []
        bf = httpx.Client(base_url=base, trust_env=False, timeout=30)
        for _ in range(25):
            codes.append(bf.post("/api/login", json={"username": "admin", "password": "wrong-" + secrets.token_hex(4)}).status_code)
        check("E. Ardıcıl səhv parollar limitlənir (429)", 429 in codes, str(sorted(set(codes))))
        check("E. Brute force-dan sonra düzgün sessiya işləməyə davam edir", admin.get("/api/auth-status").status_code == 200)
    finally:
        p.terminate()
        p.wait(10)
        log.close()
        tail = open(f"{tmp}/server.log").read()
        tb = tail.count("Traceback")
        print(f"INFO server log Traceback sayı: {tb}")
    ok = all(results)
    print(f"SECURITY_SELFTEST={'PASSED' if ok else 'FAILED'} ({sum(results)}/{len(results)})")
    sys.exit(0 if ok else 1)
