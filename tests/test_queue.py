import job_queue


def test_thread_queue_fallback_submits_to_local_executor(monkeypatch):
    monkeypatch.setenv("QUEUE_BACKEND", "thread")
    called = {}
    marker = object()

    def submit(fn, *args):
        called["fn"] = fn
        called["args"] = args
        return marker

    def task(*args):
        pass

    job_id = job_queue.enqueue_candidate(42, True, "hr-user", local_submit=submit, local_function=task)
    assert job_id.startswith("thread-42-")
    assert called["fn"] is task
    assert called["args"] == (42, True, "hr-user")


def test_redis_queue_is_opt_in(monkeypatch):
    monkeypatch.delenv("QUEUE_BACKEND", raising=False)
    assert not job_queue.redis_enabled()
    monkeypatch.setenv("QUEUE_BACKEND", "redis")
    assert job_queue.redis_enabled()
    monkeypatch.setenv("QUEUE_BACKEND", "rq")
    assert job_queue.redis_enabled()
