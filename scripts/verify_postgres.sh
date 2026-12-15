#!/usr/bin/env bash
# Disposable PostgreSQL only. Never point this at production.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${CVATS_TEST_POSTGRES_URL:?Set a disposable PostgreSQL database URL}"
python - <<'PY'
import os, db
from concurrent.futures import ThreadPoolExecutor
db.DATABASE_URL=os.environ['CVATS_TEST_POSTGRES_URL']
assert db.using_postgres()
db.init()
def check(i):
    with db.conn() as c:
        vid=c.execute('INSERT INTO vacancies(title,criteria_json) VALUES(?,?)', (f'Parallel probe {i}', '{}')).lastrowid
        assert c.execute('SELECT title FROM vacancies WHERE id=?',(vid,)).fetchone()['title']==f'Parallel probe {i}'
        c.execute('DELETE FROM vacancies WHERE id=?',(vid,))
        return 1
with ThreadPoolExecutor(max_workers=8) as pool:
    assert list(pool.map(check, range(40))) == [1]*40
print('PostgreSQL schema initialization and 40 parallel write/read/delete transactions passed')
PY
