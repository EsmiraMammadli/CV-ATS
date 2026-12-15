import json
import pytest
import staging_budget
import observability


def test_staging_budget_survives_retries(tmp_path, monkeypatch):
    for key,value in {"ATS_PROVIDER_STAGING":"1","ATS_TEST_SPEND_APPROVED":"0",
                      "ATS_TEST_BUDGET_LEDGER":str(tmp_path/"ledger"),"AI_AZURE_OCR_COST_PER_1000_PAGES_USD":"2500"}.items():
        monkeypatch.setenv(key,value)
    with pytest.raises(ValueError):
        staging_budget.reserve("azure","prebuilt-read")
    monkeypatch.setenv("ATS_TEST_SPEND_APPROVED","1")
    for _ in range(2):
        staging_budget.reserve("azure","prebuilt-read")
    with pytest.raises(ValueError):
        staging_budget.reserve("azure","prebuilt-read")


def test_sentry_drops_personal_context():
    secret = "SYNTHETIC_PRIVATE"
    event = {"request":{"url":secret}, "transaction":secret, "extra":{"cv":secret},
             "breadcrumbs":{"values":[{"message":secret}]}, "user":{"email":secret},
             "exception":{"values":[{"type":"ValueError","value":secret, "stacktrace":{"frames":[{"vars":{"data":secret}}]}}]}}
    for scrub in (observability.scrub_event, observability.scrub_transaction):
        result = scrub(event, {})
        assert secret not in json.dumps(result)
        assert result["exception"]["values"][0]["type"] == "ValueError"


def test_bucket_usage_pagination(monkeypatch):
    from types import SimpleNamespace
    import oracle_storage
    seen = []
    class API:
        def list_objects(self, namespace, bucket, fields, start):
            seen.append(start)
            data = SimpleNamespace(objects=[SimpleNamespace(size=1024)], next_start_with=None if start else "next")
            return SimpleNamespace(data=data)
    monkeypatch.setattr(oracle_storage, "client", API)
    monkeypatch.setattr(oracle_storage, "settings", lambda: {"namespace":"test","bucket":"test"})
    assert oracle_storage.bucket_usage_bytes() == 2048 and seen == [None,"next"]


def test_sentry_sdk_synthetic_envelope(monkeypatch):
    import sentry_sdk
    import main
    from sentry_sdk.transport import Transport
    events = []
    class Capture(Transport):
        def capture_envelope(self, envelope):
            for item in envelope.items:
                if item.type == "event":
                    events.append(item.payload.json)
    init = sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda **opts: init(transport=Capture(), **opts))
    monkeypatch.setenv("SENTRY_DSN","https://abc@example.invalid/1")
    old = sentry_sdk.get_client()
    try:
        main._init_sentry()
        sentry_sdk.capture_exception(ValueError("PRIVATE_SYNTHETIC"))
        assert events and "PRIVATE_SYNTHETIC" not in json.dumps(events)
    finally:
        sentry_sdk.get_client().close()
        sentry_sdk.get_global_scope().set_client(old)
