"""Synthetic candidate actions within the disposable local_browser_regression database."""
import hashlib
import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from playwright.sync_api import sync_playwright


def exercise(database, base, executable):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=executable)
        try:
            for width, lang, answer in ((390, "az", "accept"), (1440, "en", "decline")):
                token, offer = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
                with sqlite3.connect(database) as c:
                    vid = c.execute("INSERT INTO vacancies(title,criteria_json) VALUES('Synthetic role','{}')").lastrowid
                    cid = c.execute("INSERT INTO candidates(vacancy_id,filename,stage) VALUES(?,'synthetic.txt','Interview')",(vid,)).lastrowid
                    slot = (datetime.now(timezone.utc) + timedelta(days=7)).strftime("%Y-%m-%d %H:%M")
                    # R3: imtina ssenarisi SON təklifdir (final=1): "Uyğun deyil" təsdiqdən sonra müsahibəni ləğv edir
                    c.execute("INSERT INTO schedules(candidate_id,token,slots_json,expires_at,duration_min,final) VALUES(?,?,?,'2099-01-01',45,?)",
                              (cid,token,json.dumps([slot]),0 if answer=="accept" else 1))
                page = browser.new_page(viewport={"width":width,"height":850})
                page.goto(f"{base}/schedule.html?token={token}")
                if answer != "accept":
                    page.locator("#finalNote").wait_for()
                    page.once("dialog", lambda d: d.accept())
                with page.expect_response(lambda r: r.url.endswith("/respond") and r.request.method=="POST") as response:
                    page.locator("#yes" if answer=="accept" else "#no").click()
                assert response.value.ok
                with sqlite3.connect(database) as c:
                    assert c.execute("SELECT status FROM schedules WHERE token=?", (token,)).fetchone()[0] == ("booked" if answer=="accept" else "cancelled")
                    c.execute("UPDATE candidates SET stage='Offer' WHERE id=?", (cid,))
                    c.execute("INSERT INTO offer_responses(candidate_id,token_hash,lang,offer_when,offer_location,deadline_at) VALUES(?,?,?,'2099-01-02 09:00','Synthetic office','2099-01-01 10:00:00')",
                              (cid,hashlib.sha256(offer.encode()).hexdigest(),lang))
                page.goto(f"{base}/offer.html?token={offer}")
                page.locator("#"+answer).click()
                page.locator("#done").wait_for()
                with sqlite3.connect(database) as c:
                    assert c.execute("SELECT status FROM offer_responses WHERE candidate_id=?", (cid,)).fetchone()[0] == ("accepted" if answer=="accept" else "declined")
                    if answer=="accept":
                        assert c.execute("SELECT stage FROM candidates WHERE id=?", (cid,)).fetchone()[0] == "Accepted"
                page.close()
                print(f"candidate_browser width={width} language={lang} response={answer} OK", flush=True)
        finally:
            browser.close()
