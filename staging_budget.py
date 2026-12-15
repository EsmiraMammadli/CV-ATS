"""Persistent conservative reservations for the isolated provider test deployment."""
from decimal import Decimal, ROUND_CEILING
import os
import sqlite3
from pathlib import Path


def active():
    return os.environ.get("ATS_PROVIDER_STAGING") == "1"


def reserve(provider, model):
    if not active():
        return
    if os.getenv("ATS_TEST_SPEND_APPROVED") != "1":
        raise ValueError("Ödənişli staging test büdcəsi təsdiqlənməyib")
    def rate(key):
        value = Decimal(os.environ[key])
        if not value.is_finite() or value <= 0:
            raise ValueError("Müvafiq regional tarif təsdiqlənməlidir")
        return value
    if provider == "gemini" and model == os.environ.get("ATS_TEST_PRICED_MODEL") and "latest" not in model:
        # Reserve the full verified model context, including billed reasoning tokens.
        usd = (rate("ATS_TEST_MAX_INPUT_TOKENS") * rate("AI_INPUT_COST_PER_MILLION_USD")
               + rate("ATS_TEST_MAX_OUTPUT_TOKENS") * rate("AI_OUTPUT_COST_PER_MILLION_USD")) / 1000000
    elif provider == "azure" and model == "prebuilt-read":
        usd = rate("AI_AZURE_OCR_COST_PER_1000_PAGES_USD") / 1000
    else:
        raise ValueError("Bu model üçün staging tarifi təsdiqlənməyib")
    micros = int((usd * 1000000).to_integral_value(rounding=ROUND_CEILING))
    ledger = Path(os.environ["ATS_TEST_BUDGET_LEDGER"])
    with sqlite3.connect(ledger, timeout=30) as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("CREATE TABLE IF NOT EXISTS reservations(provider TEXT, micros INTEGER)")
        used = c.execute("SELECT COALESCE(sum(micros),0) FROM reservations WHERE provider=?", (provider,)).fetchone()[0]
        if used + micros > 5000000:
            raise ValueError("Provayder üzrə 5 USD staging limiti")
        c.execute("INSERT INTO reservations VALUES(?,?)", (provider, micros))
