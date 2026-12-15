"""Run one durable CV-ATS RQ worker: python queue_worker.py"""
import os
from dotenv import load_dotenv

load_dotenv()
os.environ["CVATS_QUEUE_WORKER"] = "1"
os.environ.setdefault("QUEUE_BACKEND", "redis")

from redis import Redis
from rq import Queue, Worker

url = (os.getenv("REDIS_URL") or "redis://redis:6379/0").strip()
connection = Redis.from_url(url, socket_connect_timeout=10, health_check_interval=30)
connection.ping()
queue_name = os.getenv("RQ_QUEUE_NAME", "cvats")
queue = Queue(queue_name, connection=connection,
              default_timeout=int(os.getenv("RQ_JOB_TIMEOUT", "3600")))
print(f"CV-ATS RQ worker başladı. Queue: {queue_name}", flush=True)
Worker([queue], connection=connection).work(with_scheduler=False)
