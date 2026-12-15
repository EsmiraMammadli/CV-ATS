"""Copy an existing CV-ATS SQLite database into an initialized PostgreSQL database.

Run inside the application container:
  python migrate_sqlite_to_postgres.py /data/ats.db
The script never deletes source data and refuses to overwrite non-empty target tables.
"""
import argparse
import os
import re
import sqlite3
import sys

from dotenv import load_dotenv
load_dotenv()

import psycopg2
from psycopg2 import sql


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("sqlite_file", help="Path to the existing ats.db")
    args = ap.parse_args()
    url = (os.getenv("DATABASE_URL") or "").strip()
    if not url.startswith(("postgres://", "postgresql://")):
        ap.error("DATABASE_URL PostgreSQL bağlantısı olmalıdır")
    if not os.path.isfile(args.sqlite_file):
        ap.error(f"SQLite faylı tapılmadı: {args.sqlite_file}")

    src = sqlite3.connect(f"file:{os.path.abspath(args.sqlite_file)}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    tables = [r[0] for r in src.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
    )]
    dst = psycopg2.connect(url, connect_timeout=15)
    try:
        with dst:
            with dst.cursor() as cur:
                # Ensure all current schema migrations have been applied.
                import db
                db.init()
                for table in tables:
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
                        raise RuntimeError(f"Etibarsız cədvəl adı: {table}")
                    cur.execute(sql.SQL("SELECT COUNT(*) FROM {} ").format(sql.Identifier(table)))
                    if cur.fetchone()[0]:
                        raise RuntimeError(f"Hədəf bazada '{table}' boş deyil. Heç bir məlumat yazılmadı.")

                cur.execute("SET session_replication_role = replica")
                totals = {}
                for table in tables:
                    rows = src.execute(f'SELECT * FROM "{table}"').fetchall()
                    if not rows:
                        totals[table] = 0
                        continue
                    cols = rows[0].keys()
                    insert = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                        sql.Identifier(table),
                        sql.SQL(",").join(map(sql.Identifier, cols)),
                        sql.SQL(",").join(sql.Placeholder() for _ in cols),
                    )
                    cur.executemany(insert, [tuple(row[col] for col in cols) for row in rows])
                    totals[table] = len(rows)

                # Keep generated IDs above the imported maximum.
                for table in tables:
                    if "id" in [r[1] for r in src.execute(f'PRAGMA table_info("{table}")')]:
                        cur.execute("SELECT pg_get_serial_sequence(%s, 'id')", (table,))
                        seq = cur.fetchone()[0]
                        if seq:
                            cur.execute(sql.SQL("SELECT COALESCE(MAX(id), 0) FROM {} ").format(sql.Identifier(table)))
                            maximum = cur.fetchone()[0]
                            cur.execute("SELECT setval(%s, %s, %s)", (seq, max(1, maximum), maximum > 0))
                cur.execute("SET session_replication_role = origin")
        print("SQLite məlumatları PostgreSQL-ə köçürüldü:")
        for table, count in totals.items():
            print(f"  {table}: {count}")
        print("Mənbə SQLite faylı dəyişdirilmədi. Uploads qovluğunu ayrıca olduğu kimi saxlayın.")
    finally:
        dst.close()
        src.close()


if __name__ == "__main__":
    main()
