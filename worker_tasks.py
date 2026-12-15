"""RQ task entry points. Import the FastAPI application lazily inside the worker."""
import logging
import os

log = logging.getLogger(__name__)


def process_candidate_job(candidate_id: int, rescore: bool = False, actor_name: str | None = None):
    from rq import get_current_job
    import job_queue

    job = get_current_job()
    job_id = job.id if job else ""
    redis_conn = job_queue._redis_connection()
    lock_timeout = int(os.getenv("RQ_JOB_TIMEOUT", "3600")) + 120
    process_lock = redis_conn.lock(f"cvats:processing-candidate:{int(candidate_id)}",
                                   timeout=lock_timeout, blocking_timeout=0)
    if not process_lock.acquire(blocking=False):
        log.info("Candidate %s is already being processed; duplicate job skipped", candidate_id)
        return {"skipped": "already_processing"}
    try:
        # Importing main initializes DB schema and processing dependencies. The
        # web-only pending-job recovery is guarded by CVATS_QUEUE_WORKER.
        import main
        with main.db.conn() as c:
            row = c.execute("SELECT status FROM candidates WHERE id=?", (int(candidate_id),)).fetchone()
            if not row or row["status"] not in {"queued", "processing"}:
                return {"skipped": "candidate_not_pending"}
        return main.process_candidate(int(candidate_id), bool(rescore), actor_name)
    finally:
        try:
            process_lock.release()
        except Exception:
            log.exception("Could not release candidate processing lock")
        if job_id:
            job_queue.clear_active(int(candidate_id), job_id)
