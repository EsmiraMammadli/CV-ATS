"""Sentry qoşulmasını yoxlayır: tətbiqin özü ilə eyni təmizləmə (scrub) parametrləri ilə bir test hadisəsi göndərir.

İşlətmə (server, konteyner daxilində):
    docker compose exec -T app python scripts/sentry_test.py
Nəticə: "SENTRY_TEST=SENT event_id=..." — sonra sentry.io → Issues bölməsində "ats_sentry_test" görünməlidir.
Heç bir namizəd məlumatı göndərilmir; DSN ekrana çap olunmur.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        print("SENTRY_TEST=SKIPPED SENTRY_DSN boşdur")
        return 2
    try:
        import sentry_sdk
    except ImportError:
        print("SENTRY_TEST=FAILED sentry-sdk qurulmayıb")
        return 1
    import observability

    sentry_sdk.init(
        dsn=dsn, environment=os.getenv("SENTRY_ENV", "production"),
        send_default_pii=False, include_local_variables=False, max_request_body_size="never",
        traces_sample_rate=0, before_send=observability.scrub_event,
    )
    event_id = sentry_sdk.capture_message("ats_sentry_test", level="warning")
    sentry_sdk.flush(timeout=10)
    if not event_id:
        print("SENTRY_TEST=FAILED hadisə yaranmadı")
        return 1
    print(f"SENTRY_TEST=SENT event_id={event_id} env={os.getenv('SENTRY_ENV', 'production')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
