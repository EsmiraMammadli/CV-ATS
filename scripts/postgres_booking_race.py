"""Exercise the two public booking APIs against a disposable loopback PostgreSQL."""
import os
import sys
import tempfile
import secrets
import json
from pathlib import Path
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, timedelta, timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
import psycopg2

url=os.environ["CVATS_TEST_POSTGRES_URL"]
if urlsplit(url).hostname not in ("localhost","127.0.0.1"): sys.exit("Disposable loopback server required")
with psycopg2.connect(url) as conn:
    with conn.cursor() as cursor:
        cursor.execute("SELECT 1 FROM information_schema.tables WHERE table_schema='public' LIMIT 1")
        if cursor.fetchone(): sys.exit("New database required")
with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(DATABASE_URL=url,DB_PATH=tmp+"/unused",UPLOAD_DIR=tmp+"/uploads",BACKUP_DIR=tmp+"/backups",
                      BACKUP_ENABLED="0",BACKUP_OCI_ENABLED="0",SMTP_HOST="",SECRET_KEY=secrets.token_hex(32),
                      ADMIN_PASSWORD=secrets.token_hex(16),PYTHON_DOTENV_DISABLED="1")
    import main, db
    db.init()
    tokens=[secrets.token_urlsafe(24),secrets.token_urlsafe(24)]
    with db.conn() as c:
        vid=c.execute("INSERT INTO vacancies(title,criteria_json) VALUES('Synthetic race','{}')").lastrowid
        uid=c.execute("INSERT INTO users(username,password_hash,role) VALUES('synthetic-hr','disabled','hr')").lastrowid
        for i,tok in enumerate(tokens):
            cid=c.execute("INSERT INTO candidates(vacancy_id,filename) VALUES(?,'synthetic')",(vid,)).lastrowid
            slot=(datetime.now(timezone.utc)+timedelta(days=7,minutes=i*30)).strftime("%Y-%m-%d %H:%M")
            c.execute("INSERT INTO schedules(candidate_id,created_by_id,token,status,slots_json,duration_min,expires_at) VALUES(?,?,?,'open',?,45,'2099-01-01')",
                      (cid,uid,tok,json.dumps([slot])))
    barrier=Barrier(2)
    def book(i):
        with TestClient(main.app,base_url="http://testserver") as client:
            barrier.wait(timeout=10)
            route,body=("respond",{"response":"yes"}) if i else ("book",{"slot":0})
            return client.post(f"/api/public/schedule/{tokens[i]}/{route}",json=body).status_code
    with ThreadPoolExecutor(max_workers=2) as workers:
        statuses=sorted(workers.map(book,range(2)))
    assert statuses==[200,409],statuses
    with db.conn() as c:
        assert c.execute("SELECT COUNT(*) n FROM schedules WHERE status='booked'").fetchone()["n"]==1
    print("PostgreSQL public booking overlap race: one accepted, one conflict")
