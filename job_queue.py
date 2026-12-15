"""Durable Redis/RQ queue with an in-process fallback for local development."""
import logging
import os
import uuid

log = logging.getLogger(__name__)


def redis_enabled() -> bool:
    return (os.getenv("QUEUE_BACKEND", "thread") or "thread").strip().lower() in {"redis", "rq"}


def _redis_connection():
    import redis
    url = (os.getenv("REDIS_URL") or "").strip()
    if not url:
        raise RuntimeError("QUEUE_BACKEND=redis üçün REDIS_URL təyin edilməlidir")
    client = redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=10,
                                  health_check_interval=30, decode_responses=False)
    client.ping()
    return client


def enqueue_candidate(candidate_id: int, rescore: bool = False, actor_name: str | None = None,
                      local_submit=None, local_function=None) -> str:
    """Enqueue once per candidate while a job is active; return its job ID."""
    if not redis_enabled():
        if local_submit is None or local_function is None:
            raise RuntimeError("Thread növbəsi üçün local_submit/local_function verilməlidir")
        future = local_submit(local_function, candidate_id, rescore, actor_name)
        return f"thread-{candidate_id}-{id(future)}"

    from rq import Queue
    from rq.job import Job

    redis_conn = _redis_connection()
    queue_name = os.getenv("RQ_QUEUE_NAME", "cvats")
    queue = Queue(queue_name, connection=redis_conn,
                  default_timeout=int(os.getenv("RQ_JOB_TIMEOUT", "3600")))
    active_key = f"cvats:active-candidate:{int(candidate_id)}"
    lock = redis_conn.lock(f"cvats:enqueue-lock:{int(candidate_id)}", timeout=15, blocking_timeout=10)
    with lock:
        current_id = redis_conn.get(active_key)
        if current_id:
            if isinstance(current_id, bytes):
                current_id = current_id.decode("utf-8", "ignore")
            try:
                current = Job.fetch(current_id, connection=redis_conn)
                status = current.get_status(refresh=True)
                status = getattr(status, "value", str(status)).lower()
                if status in {"queued", "started", "deferred", "scheduled"}:
                    return current_id
            except Exception:
                pass
            redis_conn.delete(active_key)

        job_id = f"cvats-candidate-{candidate_id}-{uuid.uuid4().hex[:12]}"
        job = queue.enqueue(
            "worker_tasks.process_candidate_job",
            int(candidate_id), bool(rescore), actor_name, job_id=job_id,
            job_timeout=int(os.getenv("RQ_JOB_TIMEOUT", "3600")),
            result_ttl=int(os.getenv("RQ_RESULT_TTL", "86400")),
            failure_ttl=int(os.getenv("RQ_FAILURE_TTL", "604800")),
        )
        redis_conn.set(active_key, job.id)
        log.info("Candidate %s queued as %s", candidate_id, job.id)
        return job.id


def clear_active(candidate_id: int, job_id: str) -> None:
    """Remove the active pointer only if it still points to this exact job."""
    if not redis_enabled():
        return
    try:
        redis_conn = _redis_connection()
        key = f"cvats:active-candidate:{int(candidate_id)}"
        # Compare-and-delete avoids a completed old attempt clearing a newer job.
        with redis_conn.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(key)
                    value = pipe.get(key)
                    if value and value.decode("utf-8", "ignore") == job_id:
                        pipe.multi()
                        pipe.delete(key)
                        pipe.execute()
                    else:
                        pipe.unwatch()
                    break
                except Exception:
                    pipe.reset()
                    raise
    except Exception:
        log.exception("Could not clear active queue pointer for candidate %s", candidate_id)
