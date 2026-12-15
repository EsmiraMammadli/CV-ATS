"""PII-conscious application logging configuration."""
import json
import logging
import logging.handlers
import os
import sys
from datetime import datetime, timezone


class JsonFormatter(logging.Formatter):
    def format(self, record):
        item = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("http_method", "route", "status_code", "duration_ms", "candidate_id", "job_id"):
            value = getattr(record, key, None)
            if value is not None:
                item[key] = value
        if record.exc_info:
            item["exception"] = self.formatException(record.exc_info)
        return json.dumps(item, ensure_ascii=False, separators=(",", ":"))


def configure_logging():
    level_name = (os.getenv("LOG_LEVEL") or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    handlers = [logging.StreamHandler(sys.stdout)]
    path = (os.getenv("LOG_FILE") or "").strip()
    if path:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            path, maxBytes=int(os.getenv("LOG_MAX_BYTES", "10485760")),
            backupCount=int(os.getenv("LOG_BACKUP_COUNT", "5")), encoding="utf-8"
        ))
    formatter = JsonFormatter() if os.getenv("LOG_FORMAT", "json").lower() == "json" else logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    for handler in handlers:
        handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    for handler in handlers:
        root.addHandler(handler)
    # Access logs may include one-time tokens in URL paths; use sanitized ASGI logs instead.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    # Transport INFO/DEBUG messages include full URLs, including one-time ATS links.
    for transport in ("httpx", "httpx2", "httpcore", "httpcore2", "urllib3", "azure.core.pipeline.policies.http_logging_policy"):
        logging.getLogger(transport).setLevel(logging.WARNING)


def scrub_event(event, _hint):
    """Build the outbound payload from known-safe fields."""
    safe = {k: event[k] for k in ("event_id", "timestamp", "environment", "level", "platform") if k in event}
    exceptions = []
    for exc in event.get("exception", {}).get("values", []):
        frames = [{k: frame[k] for k in ("module", "function", "lineno") if k in frame}
                  for frame in exc.get("stacktrace", {}).get("frames", [])]
        exceptions.append({"type": exc.get("type", "Error"), "stacktrace": {"frames": frames}})
    if exceptions:
        safe["exception"] = {"values": exceptions}
    else:
        message = event.get("logentry", {}).get("formatted") or event.get("message")
        allowed = {"ats_bucket_capacity_warning", "ats_disk_capacity_warning", "ats_capacity_check_failed", "ats_backup_failed", "ats_operation_failed_email", "ats_operation_failed_oracle_backup",
                   "ats_operation_failed_sync_booking", "ats_operation_failed_unsync_booking", "ats_sentry_test"}
        safe["message"] = message if isinstance(message, str) and message in allowed else "ATS application event"
    return safe


def scrub_transaction(event, hint):
    safe = scrub_event(event, hint)
    safe.update(type="transaction", transaction="ATS request", start_timestamp=event.get("start_timestamp"))
    trace = event.get("contexts", {}).get("trace", {})
    safe["contexts"] = {"trace": {k: trace[k] for k in ("trace_id", "span_id", "parent_span_id") if k in trace}}
    return safe


def backup_capacity(directory):
    import shutil
    import resource
    import oracle_storage

    report = {"disk_free_bytes": shutil.disk_usage(directory).free,
              "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
              "host_load_1m": os.getloadavg()[0]}
    if oracle_storage.enabled():
        report["bucket_bytes"] = oracle_storage.bucket_usage_bytes()
        limit = int(os.environ.get("BACKUP_OCI_WARN_BYTES") or 0)
        if limit > 0 and report["bucket_bytes"] >= limit:
            logging.getLogger(__name__).error("ats_bucket_capacity_warning")
    minimum = int(os.environ.get("BACKUP_DISK_WARN_BYTES") or 0)
    if minimum > 0 and report["disk_free_bytes"] < minimum:
        logging.getLogger(__name__).error("ats_disk_capacity_warning")
    return report
