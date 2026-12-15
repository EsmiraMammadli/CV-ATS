"""Operational endpoints: health, backups, and AI usage reporting."""
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter(tags=["operations"])


def _main():
    import main
    return main


@router.get("/healthz")
def healthz():
    m = _main()
    checks = {}
    try:
        with m.db.conn() as c:
            c.execute("SELECT 1").fetchone()
        checks["db"] = "ok"
    except Exception:
        checks["db"] = "fail"
    checks["uploads"] = "ok" if os.path.isdir(m.UPLOAD_DIR) and os.access(m.UPLOAD_DIR, os.W_OK) else "fail"
    if m.backup.enabled():
        age = m.backup.latest_age_hours()
        state = m.backup.status()
        checks["backup"] = "failed" if state["last_ok"] is False else ("ok" if age is not None and age < 48 else "pending" if age is None else "stale")
    healthy = checks["db"] == "ok" and checks["uploads"] == "ok" and checks.get("backup") not in ("failed", "stale")
    return JSONResponse({"status": "ok" if healthy else "degraded", "checks": checks}, status_code=200 if healthy else 503)


@router.get("/api/backup/status")
def backup_status():
    m = _main()
    result = {**m.backup.status(), "files": m.backup.listing()}
    result.pop("dir", None)
    result.pop("last_error", None)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/api/backup/run")
def backup_run(request: Request):
    m = _main()
    if not m.limiter.hit(f"backup-run:{m.actor(request)}", 3, 600):
        raise HTTPException(429, "Çox tez-tez. Bir az gözləyin")
    try:
        path = m.backup.run()
    except Exception as e:
        raise HTTPException(500, "Nüsxə alınmadı. Server jurnalını yoxlayın.")
    return {"ok": True, "name": os.path.basename(path)}


@router.post("/api/backup/oracle/retry")
def oracle_retry(request: Request):
    m = _main()
    user = getattr(request.state, "user", None)

    if not user or user["role"] != "admin":
        raise HTTPException(403, "Yalnız admin üçün")

    if not m.limiter.hit(f"oracle-retry:{m.actor(request)}", 3, 600):
        raise HTTPException(429, "Bir az gözləyin")

    try:
        return m.backup.retry_oracle_failed()
    except ValueError:
        raise HTTPException(409, "Oracle backup aktiv deyil və ya konfiqurasiya yanlışdır")
    except Exception:
        raise HTTPException(500, "Backup növbəsi yenilənmədi")


@router.get("/api/backup/download/{name}")
def backup_download(name: str):
    m = _main()
    if name not in {f["name"] for f in m.backup.listing()}:
        raise HTTPException(404, "Tapılmadı")
    return FileResponse(os.path.join(m.backup._dir(), name), filename=name, media_type="application/octet-stream" if name.endswith(".enc") else "application/gzip", headers={"Cache-Control": "no-store"})


@router.get("/api/admin/ai-usage")
def admin_ai_usage(request: Request, days: int = 30):
    m = _main()
    user = getattr(request.state, "user", None) or m.LOCAL_USER
    if user["role"] != "admin":
        raise HTTPException(403, "AI xərc hesabatı yalnız admin üçündür")
    return m.ai_usage.summary(days)
