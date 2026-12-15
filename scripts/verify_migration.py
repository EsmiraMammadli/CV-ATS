"""Destructive only to a newly created disposable SQLite source; PG target must be empty."""
import os, sys, tempfile, subprocess, sqlite3
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import db
url=os.environ['CVATS_TEST_POSTGRES_URL']
with tempfile.TemporaryDirectory() as tmp:
    db.DATABASE_URL=''; db.DB_PATH=str(Path(tmp)/'source.db'); db.init()
    with db.conn() as c:
        vid=c.execute('INSERT INTO vacancies(title,criteria_json) VALUES(?,?)', ('Migration probe','{}')).lastrowid
        cid=c.execute('INSERT INTO candidates(vacancy_id,filename) VALUES(?,?)',(vid,'synthetic.docx')).lastrowid
        tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        counts={t:c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    subprocess.run([sys.executable,str(Path(__file__).resolve().parents[1]/'migrate_sqlite_to_postgres.py'),db.DB_PATH],env={**os.environ,'DATABASE_URL':url},check=True)
    db.DATABASE_URL=url
    with db.conn() as c:
        for t,n in counts.items():
            assert c.execute(f'SELECT COUNT(*) AS n FROM "{t}"').fetchone()['n']==n,t
        assert c.execute('SELECT filename FROM candidates WHERE id=?',(cid,)).fetchone()['filename']=='synthetic.docx'
        new=c.execute('INSERT INTO vacancies(title,criteria_json) VALUES(?,?)',('Sequence probe','{}')).lastrowid
        assert new>vid
        import dedupe
        assert dedupe.for_candidate(c,cid)==[]
print('Migration row counts, sample data and sequence verified')
