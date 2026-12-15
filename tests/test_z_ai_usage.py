import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db
import ai_usage


def test_ai_usage_records_tokens_and_configurable_cost(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATABASE_URL", "")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "usage.db"))
    monkeypatch.setenv("AI_INPUT_COST_PER_MILLION_USD", "2")
    monkeypatch.setenv("AI_OUTPUT_COST_PER_MILLION_USD", "8")
    monkeypatch.setenv("AI_EMBEDDING_COST_PER_MILLION_USD", "0.5")
    monkeypatch.setenv("AI_AZURE_OCR_COST_PER_1000_PAGES_USD", "3")
    db.init()

    ai_usage.record_usage("google", "gemini-test", "generate_content", 1_000_000, 500_000, "req-1")
    ai_usage.record_usage("google", "gemini-embedding-001", "embedding", 1_000_000, 0, "req-2")
    ai_usage.record_usage("azure", "prebuilt-read", "document_ocr", request_id="req-3", units=1000, unit_type="pages")
    result = ai_usage.summary(30)

    assert result["totals"]["calls"] == 3
    assert result["totals"]["input_tokens"] == 2_000_000
    assert result["totals"]["output_tokens"] == 500_000
    assert result["totals"]["pages"] == 1000
    assert result["totals"]["estimated_cost_usd"] == 9.5
    assert result["cost_rates_configured"] is True


def test_ai_usage_does_not_store_prompt_text(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATABASE_URL", "")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "usage.db"))
    db.init()
    ai_usage.record_usage("google", "gemini-test", "generate_content", 10, 5)
    with db.conn() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(ai_usage)")}
        assert "prompt" not in cols and "response_text" not in cols
