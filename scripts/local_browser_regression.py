"""Exercise desktop/mobile against a fresh disposable, loopback-only SQLite process."""
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import httpx

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    base_env = {key: os.environ[key] for key in ("PATH", "HOME", "LD_LIBRARY_PATH", "LANG") if key in os.environ}
    pw = secrets.token_urlsafe(28)
    env = dict(base_env, PYTHONPATH=str(root), DB_PATH=f"{tmp}/db", UPLOAD_DIR=f"{tmp}/uploads",
               BACKUP_DIR=f"{tmp}/backups", BACKUP_ENABLED="0", COOKIE_SECURE="0", ADMIN_PASSWORD=pw,
               SECRET_KEY=secrets.token_hex(32), PYTHON_DOTENV_DISABLED="1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    def start():
        return subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port),
                                 "--host", "127.0.0.1", "--no-access-log"], env=env, cwd=root, stdout=subprocess.DEVNULL)
    def ready():
        for _ in range(100):
            try:
                if httpx.get(base + "/healthz", trust_env=False).is_success: return
            except httpx.HTTPError: pass
            time.sleep(.1)
        raise RuntimeError("Staging server did not become healthy")
    for run in range(2):
        proc = start()
        try:
            ready()
            if run == 0:
                with httpx.Client(base_url=base, trust_env=False) as client:
                    client.post("/api/login", json={"username":"admin","password":pw}).raise_for_status()
                    r=client.post("/api/users",json={"username":"browser-hr","role":"hr","email":"hr@example.invalid","password":pw})
                    r.raise_for_status()
                    from urllib.parse import urlsplit, parse_qs
                    token=parse_qs(urlsplit(r.json()["link"]).query)["token"][0]
                    client.post("/api/verify/confirm",json={"token":token,"password":pw}).raise_for_status()
                from candidate_browser import exercise
                exercise(env["DB_PATH"], base, os.getenv("CVATS_CHROMIUM"))
                params = ["--chromium", os.environ["CVATS_CHROMIUM"]] if "CVATS_CHROMIUM" in os.environ else []
                subprocess.run([sys.executable,str(root/"scripts/browser_smoke.py"),"--base",base,*params],check=True,
                               env=dict(env, STAGING_ADMIN_USERNAME="admin",STAGING_ADMIN_PASSWORD=pw,
                                        STAGING_HR_USERNAME="browser-hr",STAGING_HR_PASSWORD=pw,REQUIRE_AUTH_BROWSER="1"))
            subprocess.run([sys.executable,str(root/"scripts/load_health.py"),base,"--requests",str(20 if run else 100)],check=True)
        finally:
            proc.terminate()
            proc.wait(10)
