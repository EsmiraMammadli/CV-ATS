import os
import re
import sqlite3
from contextlib import contextmanager

DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
DB_PATH = os.getenv("DB_PATH", "ats.db")


def using_postgres() -> bool:
    return DATABASE_URL.startswith(("postgres://", "postgresql://"))


class _Cursor:
    """Small DB-API compatibility layer: qmark SQL + SQLite-like lastrowid."""
    def __init__(self, cursor, lastrowid=None):
        self._cursor = cursor
        self.lastrowid = lastrowid
        self.rowcount = cursor.rowcount
        self.description = cursor.description

    def fetchone(self): return self._cursor.fetchone()
    def fetchall(self): return self._cursor.fetchall()
    def __iter__(self): return iter(self._cursor)


class _PostgresConnection:
    def __init__(self, raw): self.raw = raw
    @staticmethod
    def _sql(sql):
        # SQLite date modifiers are used throughout the application. PostgreSQL
        # receives an equivalent interval expression while preserving parameters.
        fmt = "'YYYY-MM-DD HH24:MI:SS'"
        sql = re.sub(r"datetime\('now'\s*,\s*'([^']+)'\)", lambda m: "to_char(CURRENT_TIMESTAMP + INTERVAL '" + m.group(1) + "', " + fmt + ")", sql, flags=re.I)
        sql = re.sub(r"datetime\('now'\s*,\s*\?\)", "to_char(CURRENT_TIMESTAMP + (%s)::interval, " + fmt + ")", sql, flags=re.I)
        sql = re.sub(r"datetime\('now'\)", "to_char(CURRENT_TIMESTAMP, " + fmt + ")", sql, flags=re.I)
        # Timestamps are stored as ISO-like TEXT to retain the application's
        # existing JSON/API behavior; render PG timestamps to the same format.
        sql = re.sub(r"(?i)(=|THEN|ELSE)\s*CURRENT_TIMESTAMP\b", lambda m: m.group(1) + " to_char(CURRENT_TIMESTAMP, " + fmt + ")", sql)
        sql = sql.replace("rowid", "message_id") if "mail_imports" in sql.lower() else sql
        sql = sql.replace("?", "%s")
        return sql
    def execute(self, sql, params=()):
        from psycopg2.extras import DictCursor
        cur = self.raw.cursor(cursor_factory=DictCursor)
        translated = self._sql(sql)
        # SQLite callers use lastrowid for generated integer primary keys.
        match = re.match(r"\s*INSERT\s+INTO\s+([a-zA-Z_][\w]*)", sql, re.I)
        has_returning = bool(re.search(r"\bRETURNING\b", sql, re.I))
        if match and not has_returning and match.group(1).lower() not in {"sessions", "known_devices", "calendar_links", "mail_imports", "schedule_interviewers"}:
            translated += " RETURNING id"
            cur.execute(translated, params)
            row = cur.fetchone()
            return _Cursor(cur, row["id"] if row else None)
        cur.execute(translated, params)
        return _Cursor(cur)
    def executescript(self, script):
        # Schema DDL contains no procedural blocks; execute statements individually.
        for statement in script.split(";"):
            if statement.strip(): self.execute(statement)
    def commit(self): self.raw.commit()
    def rollback(self): self.raw.rollback()
    def close(self): self.raw.close()


@contextmanager
def conn():
    if using_postgres():
        import psycopg2
        raw = psycopg2.connect(DATABASE_URL, connect_timeout=10)
        c = _PostgresConnection(raw)
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()
    else:
        c = sqlite3.connect(DB_PATH, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

def _cols(c, table):
    if using_postgres():
        return {r["column_name"] for r in c.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name=?", (table,)
        ).fetchall()}
    return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}


def _ensure(c, table, col, ddl):
    """Köhnə bazanı pozmadan yeni sütun əlavə edir (sadə migrasiya)."""
    if col not in _cols(c, table):
        c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def init():
    with conn() as c:
        schema = """
            CREATE TABLE IF NOT EXISTS operation_queue(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                op_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, payload TEXT NOT NULL,
                due DOUBLE PRECISION NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'pending', error TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_operation_due ON operation_queue(state,due);

            CREATE TABLE IF NOT EXISTS rate_limit_hits(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key_hash TEXT NOT NULL,
                hit_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_rate_limit_key_time ON rate_limit_hits(key_hash, hit_at);
            CREATE TABLE IF NOT EXISTS vacancies(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                criteria_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS candidates(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vacancy_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                extracted_json TEXT,
                analysis_json TEXT,
                total REAL DEFAULT 0,
                decision TEXT,
                stage TEXT DEFAULT 'New',
                error TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(vacancy_id) REFERENCES vacancies(id)
            );
            CREATE TABLE IF NOT EXISTS notes(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS history(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                event TEXT NOT NULL,
                detail TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS vacancy_versions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vacancy_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT,
                criteria_json TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                display_name TEXT,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'hr',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS outbox(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER,
                kind TEXT NOT NULL,
                to_email TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                error TEXT,
                created_by TEXT,
                approved_by TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                sent_at TEXT
            );
            CREATE TABLE IF NOT EXISTS offer_responses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'pending',
                lang TEXT NOT NULL DEFAULT 'az',
                offer_when TEXT NOT NULL,
                offer_location TEXT NOT NULL,
                deadline_at TEXT NOT NULL,
                created_by_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                responded_at TEXT,
                FOREIGN KEY(candidate_id) REFERENCES candidates(id)
            );
            CREATE INDEX IF NOT EXISTS idx_offer_responses_candidate
                ON offer_responses(candidate_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_offer_responses_token
                ON offer_responses(token_hash);
            CREATE TABLE IF NOT EXISTS erasure_requests(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                email TEXT,
                token_hash TEXT,
                status TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                done_at TEXT,
                done_by TEXT,
                removed INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS password_resets(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_pr_tok ON password_resets(token_hash);
            CREATE TABLE IF NOT EXISTS recovery_codes(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                code_hash TEXT NOT NULL,
                used_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_rc_u ON recovery_codes(user_id);
            CREATE TABLE IF NOT EXISTS email_actions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                token_hash TEXT NOT NULL,
                payload TEXT,
                expires_at TEXT NOT NULL,
                used_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_ea_tok ON email_actions(token_hash);
            CREATE TABLE IF NOT EXISTS sessions(
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                ip TEXT,
                user_agent TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                last_seen TEXT DEFAULT CURRENT_TIMESTAMP,
                expires_at TEXT NOT NULL,
                revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_sess_u ON sessions(user_id);
            CREATE TABLE IF NOT EXISTS known_devices(
                user_id INTEGER NOT NULL,
                dev_hash TEXT NOT NULL,
                first_seen TEXT DEFAULT CURRENT_TIMESTAMP,
                last_seen TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, dev_hash)
            );
            CREATE TABLE IF NOT EXISTS activity(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                event TEXT NOT NULL,
                detail TEXT,
                ip TEXT,
                device TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_act_time ON activity(id DESC);
            CREATE TABLE IF NOT EXISTS scorecards(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT,
                scores_json TEXT NOT NULL,
                recommendation TEXT NOT NULL,
                comment TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(candidate_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS schedules(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                token TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'open',
                location TEXT,
                note TEXT,
                duration_min INTEGER NOT NULL DEFAULT 45,
                slots_json TEXT NOT NULL,
                chosen_at TEXT,
                booked_at TEXT,
                created_by TEXT,
                created_by_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                expires_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_sch_c ON schedules(candidate_id);
            CREATE TABLE IF NOT EXISTS approvals(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                vacancy_id INTEGER NOT NULL,
                requested_by TEXT,
                requested_by_id INTEGER,
                assignee_id INTEGER NOT NULL,
                assignee_name TEXT,
                kind TEXT NOT NULL DEFAULT 'general',
                note TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                decided_by TEXT,
                decided_at TEXT,
                comment TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_appr_a ON approvals(assignee_id, status);
            CREATE INDEX IF NOT EXISTS idx_appr_c ON approvals(candidate_id);
            CREATE TABLE IF NOT EXISTS feedback(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                vacancy_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT,
                criterion TEXT NOT NULL,
                verdict TEXT NOT NULL,
                comment TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(candidate_id, user_id, criterion)
            );
            CREATE INDEX IF NOT EXISTS idx_fb_v ON feedback(vacancy_id);
            CREATE TABLE IF NOT EXISTS vacancy_templates(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                criteria_json TEXT NOT NULL,
                created_by TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS mail_imports(
                message_id TEXT PRIMARY KEY,
                from_addr TEXT,
                subject TEXT,
                result TEXT NOT NULL,
                vacancy_id INTEGER,
                queued INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS calendar_links(
                user_id INTEGER NOT NULL,
                provider TEXT NOT NULL,
                account_email TEXT,
                refresh_token_enc TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, provider)
            );
            CREATE TABLE IF NOT EXISTS candidate_references(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                full_name TEXT NOT NULL,
                organization TEXT DEFAULT '',
                job_title TEXT DEFAULT '',
                email TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                relationship TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                notes TEXT DEFAULT '',
                checked_by TEXT,
                checked_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(candidate_id) REFERENCES candidates(id)
            );
            CREATE INDEX IF NOT EXISTS idx_refs_candidate ON candidate_references(candidate_id);
            CREATE TABLE IF NOT EXISTS candidate_embeddings(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL UNIQUE,
                model TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                embedding_json TEXT NOT NULL,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(candidate_id) REFERENCES candidates(id)
            );
            CREATE TABLE IF NOT EXISTS candidate_documents(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                content_type TEXT,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(candidate_id) REFERENCES candidates(id)
            );
            CREATE INDEX IF NOT EXISTS idx_candidate_documents_candidate
                ON candidate_documents(candidate_id, id DESC);
            CREATE TABLE IF NOT EXISTS candidate_portal_messages(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                body TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                answer TEXT,
                answered_by TEXT,
                answered_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(candidate_id) REFERENCES candidates(id)
            );
            CREATE INDEX IF NOT EXISTS idx_portal_messages_candidate
                ON candidate_portal_messages(candidate_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_embedding_candidate ON candidate_embeddings(candidate_id);
            CREATE TABLE IF NOT EXISTS ai_usage(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                operation TEXT NOT NULL,
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                estimated_cost_usd REAL NOT NULL DEFAULT 0,
                units REAL NOT NULL DEFAULT 0,
                unit_type TEXT NOT NULL DEFAULT 'tokens',
                request_id TEXT,
                status TEXT NOT NULL DEFAULT 'ok',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_ai_usage_time ON ai_usage(created_at);
            CREATE INDEX IF NOT EXISTS idx_ai_usage_model ON ai_usage(model, operation);
            CREATE INDEX IF NOT EXISTS idx_er_tok ON erasure_requests(token_hash);
            CREATE INDEX IF NOT EXISTS idx_out_c ON outbox(candidate_id);
            CREATE INDEX IF NOT EXISTS idx_out_to ON outbox(to_email, created_at);
            CREATE INDEX IF NOT EXISTS idx_ver_vac ON vacancy_versions(vacancy_id);
            CREATE INDEX IF NOT EXISTS idx_cand_vac ON candidates(vacancy_id);
            CREATE INDEX IF NOT EXISTS idx_notes_c ON notes(candidate_id);
            CREATE INDEX IF NOT EXISTS idx_hist_c ON history(candidate_id);
            CREATE TABLE IF NOT EXISTS candidate_trash(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                candidate_id INTEGER NOT NULL,
                vacancy_id INTEGER,
                name TEXT,
                email TEXT,
                payload TEXT NOT NULL,
                deleted_at TEXT NOT NULL,
                deleted_by TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_trash_vac ON candidate_trash(vacancy_id);
            CREATE TABLE IF NOT EXISTS schedule_interviewers(
                schedule_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                candidate_id INTEGER NOT NULL,
                PRIMARY KEY(schedule_id, user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_si_user ON schedule_interviewers(user_id);
            CREATE INDEX IF NOT EXISTS idx_si_cand ON schedule_interviewers(candidate_id);
            """
        if using_postgres():
            schema = re.sub(r"INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY", schema, flags=re.I)
            schema = re.sub(r"INTEGER PRIMARY KEY(?!\s+AUTOINCREMENT)", "BIGINT PRIMARY KEY", schema, flags=re.I)
            schema = re.sub(r"DEFAULT CURRENT_TIMESTAMP", "DEFAULT (to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS'))", schema, flags=re.I)
        c.executescript(schema)
        # köhnə versiyadan keçid üçün yeni sütunlar
        _ensure(c, "vacancies", "description", "TEXT")
        _ensure(c, "outbox", "state_at", "DOUBLE PRECISION")
        _ensure(c, "vacancies", "status", "TEXT DEFAULT 'open'")
        _ensure(c, "candidates", "stored_path", "TEXT")
        _ensure(c, "candidates", "file_hash", "TEXT")
        _ensure(c, "candidates", "name", "TEXT")
        _ensure(c, "candidates", "email", "TEXT")
        _ensure(c, "candidates", "phone", "TEXT")
        _ensure(c, "candidates", "confidence", "TEXT")
        _ensure(c, "candidates", "status", "TEXT DEFAULT 'done'")
        _ensure(c, "candidates", "interview_json", "TEXT")
        _ensure(c, "candidates", "source", "TEXT DEFAULT 'hr'")
        _ensure(c, "candidates", "consent_at", "TEXT")
        _ensure(c, "candidates", "crossborder_consent_at", "TEXT")
        # Existing talent-pool vectors have no recorded cross-border AI consent.
        # Remove them conservatively; they can be rebuilt only after both consents exist.
        c.execute("DELETE FROM candidate_embeddings WHERE candidate_id IN "
                  "(SELECT id FROM candidates WHERE crossborder_consent_at IS NULL)")
        _ensure(c, "candidates", "ack_sent_at", "TEXT")
        _ensure(c, "candidates", "talent_consent_at", "TEXT")
        _ensure(c, "candidates", "talent_until", "TEXT")
        _ensure(c, "candidates", "consent_token_hash", "TEXT")
        _ensure(c, "candidates", "consent_token_exp", "TEXT")
        _ensure(c, "ai_usage", "units", "REAL NOT NULL DEFAULT 0")
        _ensure(c, "ai_usage", "unit_type", "TEXT NOT NULL DEFAULT 'tokens'")
        _ensure(c, "users", "email", "TEXT")
        _ensure(c, "users", "pw_set", "INTEGER NOT NULL DEFAULT 0")  # qeydiyyatda parol formada yazılıb
        _ensure(c, "users", "email_verified", "INTEGER NOT NULL DEFAULT 1")  # köhnə hesablar təsdiqlənmiş sayılır
        _ensure(c, "offer_responses", "created_by_id", "INTEGER")
        _ensure(c, "candidates", "track_token", "TEXT")
        _ensure(c, "users", "failed_count", "INTEGER NOT NULL DEFAULT 0")
        _ensure(c, "users", "last_fail_at", "TEXT")
        _ensure(c, "users", "locked_until", "TEXT")
        _ensure(c, "users", "totp_secret", "TEXT")
        _ensure(c, "users", "totp_enabled", "INTEGER NOT NULL DEFAULT 0")
        _ensure(c, "users", "totp_last_step", "INTEGER NOT NULL DEFAULT 0")
        _ensure(c, "vacancies", "public_token", "TEXT")
        _ensure(c, "vacancies", "public_open", "INTEGER DEFAULT 0")
        _ensure(c, "users", "approval", "TEXT NOT NULL DEFAULT 'approved'")  # approved | pending (açıq qeydiyyat, admin təsdiqi gözlənilir)
        _ensure(c, "schedules", "cal_json", "TEXT")  # təqvimdə yaradılan hadisələr: [{provider, event_id}]
        _ensure(c, "history", "actor", "TEXT")
        _ensure(c, "notes", "author", "TEXT")
        # eyni şəxsin müxtəlif vakansiyalardakı müraciətlərini tanımaq üçün normallaşdırılmış açarlar
        _ensure(c, "candidates", "email_norm", "TEXT")
        _ensure(c, "candidates", "phone_norm", "TEXT")
        _ensure(c, "candidates", "name_norm", "TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS idx_cand_email ON candidates(email_norm)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_cand_phone ON candidates(phone_norm)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_cand_name ON candidates(name_norm)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_cand_hash ON candidates(file_hash)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_hist_ev ON history(event)")
        _ensure(c, "candidates", "interview_result_json", "TEXT")
        _ensure(c, "schedules", "reschedule_at", "TEXT")
        # R3: müsahibə axını — ləğv səbəbi, son təklif (yenidən dəyişmək olmur), namizədin boş vaxt qeydi, məktub dili
        _ensure(c, "schedules", "cancel_reason", "TEXT")
        _ensure(c, "schedules", "final", "INTEGER DEFAULT 0")
        _ensure(c, "schedules", "reschedule_note", "TEXT")
        _ensure(c, "schedules", "lang", "TEXT")
        _ensure(c, "scorecards", "notes_json", "TEXT")  # R3: hər meyar üzrə HR qeydi
        _backfill_identity(c)


def _backfill_identity(c):
    """Köhnə namizədlər üçün açarları bir dəfə doldurur (yeni sütunlar boş gəlir)."""
    import identity

    rows = c.execute(
        "SELECT id, name, email, phone FROM candidates WHERE "
        "(email_norm IS NULL AND email IS NOT NULL AND email<>'') OR "
        "(phone_norm IS NULL AND phone IS NOT NULL AND phone<>'') OR "
        "(name_norm IS NULL AND name IS NOT NULL AND name<>'')"
    ).fetchall()
    for r in rows:
        n = identity.norms(r["name"], r["email"], r["phone"])
        if any(n.values()):
            c.execute("UPDATE candidates SET name_norm=?, email_norm=?, phone_norm=? WHERE id=?",
                      (n["name_norm"], n["email_norm"], n["phone_norm"], r["id"]))


def log_event(c, candidate_id, event, detail="", actor=None):
    return c.execute(
        "INSERT INTO history(candidate_id, event, detail, actor) VALUES(?,?,?,?)",
        (candidate_id, event, detail, actor),
    ).lastrowid


# Namizədə bağlı bütün cədvəllər. Yeni cədvəl əlavə edəndə bura da yaz ki, silmə heç nəyi unutmasın.
CHILD_TABLES = ("notes", "history", "outbox", "scorecards", "schedules", "approvals", "feedback",
                "candidate_embeddings", "candidate_documents", "candidate_portal_messages",
                "offer_responses", "candidate_references", "schedule_interviewers")  # R5.1: referanslar da silinir (əvvəl qalırdı)


def erase_candidates(c, rows) -> int:
    """Namizədləri CV faylı və bütün bağlı qeydlərlə (qeyd, tarixçə, email və s.) silir.
    Müsahibə hadisələri (namizədin adı ilə) HR-ın Google/Outlook təqvimindən də silinir."""
    import json as _json
    n = 0
    events = []
    for r in rows:
        for s in c.execute("SELECT created_by_id, cal_json FROM schedules WHERE candidate_id=? AND cal_json IS NOT NULL", (r["id"],)).fetchall():
            try:
                events += [(e.get("uid") or s["created_by_id"], e["provider"], e["event_id"]) for e in _json.loads(s["cal_json"] or "[]")]
            except (ValueError, KeyError, TypeError):
                pass
        path = r["stored_path"]
        if path and os.path.exists(path):
            os.remove(path)
        for doc in c.execute("SELECT stored_path FROM candidate_documents WHERE candidate_id=?", (r["id"],)).fetchall():
            doc_path = doc["stored_path"]
            if doc_path and os.path.exists(doc_path):
                os.remove(doc_path)
        for t in CHILD_TABLES:
            c.execute(f"DELETE FROM {t} WHERE candidate_id=?", (r["id"],))
        c.execute("DELETE FROM candidates WHERE id=?", (r["id"],))
        n += 1
    if events:
        import calsync
        calsync.delete_events_detached(events)
    return n
