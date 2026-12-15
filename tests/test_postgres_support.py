import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db


def test_postgres_sql_translates_qmarks_and_datetime_intervals():
    sql = db._PostgresConnection._sql(
        "SELECT * FROM sessions WHERE expires_at > datetime('now') AND created_at > datetime('now', ?) AND id=?"
    )
    assert "to_char(CURRENT_TIMESTAMP" in sql
    assert "CURRENT_TIMESTAMP + (%s)::interval" in sql
    assert sql.endswith("id=%s")


def test_postgres_sql_translates_static_datetime_and_timestamp_updates():
    sql = db._PostgresConnection._sql(
        "UPDATE sessions SET revoked_at=CURRENT_TIMESTAMP WHERE expires_at < datetime('now','-30 days')"
    )
    assert "revoked_at= to_char(CURRENT_TIMESTAMP" in sql
    assert "CURRENT_TIMESTAMP + INTERVAL '-30 days'" in sql


def test_postgres_mode_requires_postgres_url(monkeypatch):
    monkeypatch.setattr(db, "DATABASE_URL", "postgresql://ats:secret@db/ats")
    assert db.using_postgres()
    monkeypatch.setattr(db, "DATABASE_URL", "")
    assert not db.using_postgres()
