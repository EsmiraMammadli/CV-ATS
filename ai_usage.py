"""AI usage and configurable cost accounting (USD estimates)."""
import logging
import os

import db

log = logging.getLogger(__name__)


def _rate(name: str) -> float:
    try:
        return max(0.0, float(os.getenv(name, "0") or 0))
    except ValueError:
        return 0.0


def record_usage(provider: str, model: str, operation: str, input_tokens: int = 0,
                 output_tokens: int = 0, request_id: str | None = None, status: str = "ok",
                 units: float = 0, unit_type: str = "tokens") -> None:
    """Persist token usage without ever storing prompt or CV contents."""
    try:
        input_tokens = max(0, int(input_tokens or 0))
        output_tokens = max(0, int(output_tokens or 0))
        units = max(0.0, float(units or 0))
        if operation == "embedding":
            cost = input_tokens * _rate("AI_EMBEDDING_COST_PER_MILLION_USD") / 1_000_000
        elif operation == "document_ocr":
            cost = units * _rate("AI_AZURE_OCR_COST_PER_1000_PAGES_USD") / 1000
        else:
            cost = (input_tokens * _rate("AI_INPUT_COST_PER_MILLION_USD")
                    + output_tokens * _rate("AI_OUTPUT_COST_PER_MILLION_USD")) / 1_000_000
        with db.conn() as c:
            c.execute(
                "INSERT INTO ai_usage(provider, model, operation, input_tokens, output_tokens, estimated_cost_usd, units, unit_type, request_id, status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (str(provider)[:40], str(model)[:100], str(operation)[:60], input_tokens,
                 output_tokens, cost, units, str(unit_type)[:20], (request_id or "")[:120], status[:20]),
            )
    except Exception:
        # Usage logging must never break CV processing.
        log.exception("AI usage could not be persisted")


def summary(days: int = 30) -> dict:
    days = max(1, min(int(days), 365))
    with db.conn() as c:
        totals = c.execute(
            "SELECT COUNT(*) calls, COALESCE(SUM(input_tokens),0) input_tokens, "
            "COALESCE(SUM(output_tokens),0) output_tokens, COALESCE(SUM(CASE WHEN unit_type='pages' THEN units ELSE 0 END),0) pages, "
            "COALESCE(SUM(estimated_cost_usd),0) cost_usd "
            "FROM ai_usage WHERE created_at >= datetime('now', ?)", (f"-{days} days",)
        ).fetchone()
        by_model = c.execute(
            "SELECT provider, model, operation, COUNT(*) calls, COALESCE(SUM(input_tokens),0) input_tokens, "
            "COALESCE(SUM(output_tokens),0) output_tokens, COALESCE(SUM(units),0) units, MIN(unit_type) unit_type, "
            "COALESCE(SUM(estimated_cost_usd),0) cost_usd "
            "FROM ai_usage WHERE created_at >= datetime('now', ?) GROUP BY provider, model, operation "
            "ORDER BY cost_usd DESC, calls DESC", (f"-{days} days",)
        ).fetchall()
        daily = c.execute(
            "SELECT substr(created_at,1,10) day, COUNT(*) calls, "
            "COALESCE(SUM(input_tokens),0) input_tokens, COALESCE(SUM(output_tokens),0) output_tokens, "
            "COALESCE(SUM(CASE WHEN unit_type='pages' THEN units ELSE 0 END),0) pages, "
            "COALESCE(SUM(estimated_cost_usd),0) cost_usd FROM ai_usage "
            "WHERE created_at >= datetime('now', ?) GROUP BY substr(created_at,1,10) ORDER BY day",
            (f"-{days} days",)
        ).fetchall()
    required_rates = ["AI_INPUT_COST_PER_MILLION_USD", "AI_OUTPUT_COST_PER_MILLION_USD", "AI_EMBEDDING_COST_PER_MILLION_USD"]
    if os.getenv("AZURE_DI_KEY"):
        required_rates.append("AI_AZURE_OCR_COST_PER_1000_PAGES_USD")
    configured = all(_rate(name) > 0 for name in required_rates)
    return {
        "days": days,
        "totals": {"calls": totals["calls"], "input_tokens": totals["input_tokens"],
                   "output_tokens": totals["output_tokens"], "pages": totals["pages"],
                   "estimated_cost_usd": round(float(totals["cost_usd"]), 6)},
        "by_model": [{**dict(r), "cost_usd": round(float(r["cost_usd"]), 6)} for r in by_model],
        "daily": [{**dict(r), "cost_usd": round(float(r["cost_usd"]), 6)} for r in daily],
        "cost_rates_configured": configured,
        "note": "Xərc tarifləri .env-də verilməyibsə token sayı qeydə alınır, dollar məbləği 0 görünür. Tariflər model/provayder müqaviləsinə uyğun daxil edilməlidir.",
    }
