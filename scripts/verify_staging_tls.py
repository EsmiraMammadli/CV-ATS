"""Run local Caddy and Uvicorn with disposable storage and a private test CA."""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
root=Path(__file__).resolve().parents[1]
caddy=os.environ.get("CADDY", "caddy")
def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]
with tempfile.TemporaryDirectory() as tmp:
    base=Path(tmp)
    host="staging.example.test"
    env={"PATH":os.environ["PATH"],"HOME":tmp,"XDG_DATA_HOME":tmp,"XDG_CONFIG_HOME":tmp,
         "DOMAIN":host,"DB_PATH":str(base/"ats.db"),"UPLOAD_DIR":str(base/"uploads"),
         "BACKUP_ENABLED":"0","SECRET_KEY":secrets.token_hex(32),"ADMIN_PASSWORD":secrets.token_urlsafe(32),
         "COOKIE_SECURE":"1","PYTHON_DOTENV_DISABLED":"1"}
    cfg=json.loads(subprocess.check_output([caddy,"adapt","--adapter","caddyfile","--config","scripts/Caddyfile.staging"],cwd=root,env=env))
    app_port,tls_port=port(),port()
    server=next(iter(cfg["apps"]["http"]["servers"].values()))
    server["listen"]=[f"127.0.0.1:{tls_port}"]
    def remap(item):
        if isinstance(item,dict):
            if item.get("dial")=="app:8000": item["dial"]=f"127.0.0.1:{app_port}"
            for value in item.values(): remap(value)
        elif isinstance(item,list):
            for value in item: remap(value)
    remap(server)
    cfg["admin"]={"disabled":True}
    path=base/"caddy.json"
    path.write_text(json.dumps(cfg))
    processes=[]
    try:
        for command in ([sys.executable,"-m","uvicorn","main:app","--host","127.0.0.1","--port",str(app_port)],
                        [caddy,"run","--config",str(path)]):
            processes.append(subprocess.Popen(command,cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL))
        ca=base/"caddy/pki/authorities/local/root.crt"
        for _ in range(100):
            if any(p.poll() is not None for p in processes): raise RuntimeError("Server exited")
            if ca.exists():
                result=subprocess.run(["curl","-fsS","--max-time","3","--noproxy","*","--cacert",str(ca),"--resolve",
                                       f"{host}:{tls_port}:127.0.0.1",f"https://{host}:{tls_port}/healthz"],capture_output=True)
                if result.returncode==0 and json.loads(result.stdout)["status"]=="ok":break
            time.sleep(.1)
        else: raise RuntimeError("TLS probe failed")
        print("Staging Caddy internal CA, hostname and HTTPS reverse proxy to live synthetic ATS verified")
    finally:
        for p in processes: p.terminate()
        for p in processes: p.wait(10)
