"""Synthetic concurrent queue workload; no external providers or personal data."""
from concurrent.futures import ThreadPoolExecutor
import db
import durable


def test_parallel_queue_unique_keys(monkeypatch, tmp_path):
    monkeypatch.setattr(db, 'DATABASE_URL', '')
    monkeypatch.setattr(db, 'DB_PATH', str(tmp_path / 'queue.db'))
    db.init()
    def insert(i):
        with db.conn() as c:
            durable.enqueue(c, f'probe:{i % 20}', 'sync_booking', {'sid': i % 20})
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(insert, range(100)))
    with db.conn() as c:
        assert c.execute('SELECT COUNT(*) AS n FROM operation_queue').fetchone()['n'] == 20
