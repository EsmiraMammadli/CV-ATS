"""Namizəd səbəti (R5.1).

HR-ın sildiyi namizəd dərhal yox olmur: bütün məlumatı (namizəd + bağlı qeydlər) bir JSON surət kimi
candidate_trash cədvəlinə köçürülür, CV faylı diskdə qalır. Namizəd bütün siyahılardan, axtarışdan və public
linklərdən dərhal çıxır, çünki candidates cədvəlində artıq yoxdur.
- Bərpa: eyni ID ilə geri yazılır (vakansiya mövcud olmalıdır).
- Həmişəlik silmə: CV və əlavə sənəd faylları silinir, surət silinir.
- TRASH_DAYS (standart 30) gündən sonra avtomatik həmişəlik silinir.
- Namizədin öz silinmə sorğusu (məxfilik) və vakansiyanın silinməsi səbəti keçmir: həmişəlik silir.
Səbətə atılanda aktiv müsahibə dəvətləri ləğv olunur və təqvim hadisələri silinir (namizədə məktub getmir).
"""
import json
import os
from datetime import datetime, timedelta, timezone

import db

SKIP_TABLES = {"candidate_embeddings"}  # yenidən yaradıla bilər; ikili məlumat saxlamırıq


def days() -> int:
    try:
        return max(1, min(int(os.getenv("TRASH_DAYS", "30")), 365))
    except ValueError:
        return 30


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _plain(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return v


def _row(r) -> dict:
    return {k: _plain(r[k]) for k in r.keys()}


def trash_candidates(c, ids, who: str) -> int:
    """Namizədləri səbətə atır. Qaytarır: atılan say."""
    events, n = [], 0
    for cid in ids:
        cand = c.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
        if not cand:
            continue
        for s in c.execute("SELECT created_by_id, cal_json FROM schedules WHERE candidate_id=? AND cal_json IS NOT NULL", (cid,)).fetchall():
            try:
                events += [(e.get("uid") or s["created_by_id"], e["provider"], e["event_id"]) for e in json.loads(s["cal_json"] or "[]")]
            except (ValueError, KeyError, TypeError):
                pass
        c.execute("UPDATE schedules SET status='cancelled', cancel_reason='trashed' WHERE candidate_id=? AND status IN ('open','booked')", (cid,))
        c.execute("UPDATE schedules SET cal_json=NULL WHERE candidate_id=?", (cid,))
        c.execute("UPDATE outbox SET status='superseded' WHERE candidate_id=? AND status IN ('draft','failed')", (cid,))
        children = {}
        for t in db.CHILD_TABLES:
            if t not in SKIP_TABLES:
                children[t] = [_row(r) for r in c.execute(f"SELECT * FROM {t} WHERE candidate_id=?", (cid,)).fetchall()]
        payload = {"candidate": _row(cand), "children": children, "trashed_by": who}
        c.execute("INSERT INTO candidate_trash(candidate_id, vacancy_id, name, email, payload, deleted_at, deleted_by) VALUES(?,?,?,?,?,?,?)",
                  (cid, cand["vacancy_id"], cand["name"], cand["email"], json.dumps(payload, ensure_ascii=False),
                   _now().strftime("%Y-%m-%d %H:%M:%S"), who[:100]))
        for t in db.CHILD_TABLES:
            c.execute(f"DELETE FROM {t} WHERE candidate_id=?", (cid,))
        c.execute("DELETE FROM candidates WHERE id=?", (cid,))
        n += 1
    if events:
        import calsync
        calsync.delete_events_detached(events)
    return n


def listing(c) -> list[dict]:
    out = []
    limit = days()
    for r in c.execute("SELECT t.id, t.candidate_id, t.vacancy_id, t.name, t.email, t.deleted_at, t.deleted_by, v.title AS vacancy "
                       "FROM candidate_trash t LEFT JOIN vacancies v ON v.id=t.vacancy_id ORDER BY t.id DESC").fetchall():
        d = dict(r)
        try:
            left = limit - (_now() - datetime.strptime(d["deleted_at"][:19], "%Y-%m-%d %H:%M:%S")).days
        except ValueError:
            left = limit
        d["days_left"] = max(0, left)
        d["vacancy_exists"] = d["vacancy"] is not None
        out.append(d)
    return out


def _insert(c, table: str, row: dict) -> None:
    cols = [k for k in row if k in db._cols(c, table)]
    if cols:
        c.execute(f"INSERT INTO {table}({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})", tuple(row[k] for k in cols))


def restore(c, trash_ids, who: str) -> dict:
    restored, failed = 0, []
    for tid in trash_ids:
        t = c.execute("SELECT * FROM candidate_trash WHERE id=?", (tid,)).fetchone()
        if not t:
            continue
        if not c.execute("SELECT 1 FROM vacancies WHERE id=?", (t["vacancy_id"],)).fetchone():
            failed.append({"id": tid, "name": t["name"], "reason": "Vakansiya silinib"})
            continue
        if c.execute("SELECT 1 FROM candidates WHERE id=?", (t["candidate_id"],)).fetchone():
            failed.append({"id": tid, "name": t["name"], "reason": "Namizəd artıq mövcuddur"})
            continue
        p = json.loads(t["payload"])
        _insert(c, "candidates", p["candidate"])
        for table, rows in p.get("children", {}).items():
            if table in db.CHILD_TABLES and table not in SKIP_TABLES:
                for row in rows:
                    _insert(c, table, row)
        c.execute("DELETE FROM candidate_trash WHERE id=?", (tid,))
        db.log_event(c, t["candidate_id"], "trash", "Səbətdən bərpa edildi (müsahibə dəvətləri ləğv olunmuş qalır)", actor=who)
        restored += 1
    return {"restored": restored, "failed": failed}


def purge(c, trash_ids) -> int:
    """Həmişəlik silir: CV və əlavə sənəd faylları da."""
    n = 0
    for tid in trash_ids:
        t = c.execute("SELECT payload FROM candidate_trash WHERE id=?", (tid,)).fetchone()
        if not t:
            continue
        try:
            p = json.loads(t["payload"])
        except ValueError:
            p = {}
        paths = [(p.get("candidate") or {}).get("stored_path")]
        paths += [d.get("stored_path") for d in (p.get("children") or {}).get("candidate_documents", [])]
        for path in paths:
            if path and os.path.exists(path):
                os.remove(path)
        c.execute("DELETE FROM candidate_trash WHERE id=?", (tid,))
        n += 1
    return n


def purge_vacancy(c, vid: int) -> int:
    return purge(c, [r["id"] for r in c.execute("SELECT id FROM candidate_trash WHERE vacancy_id=?", (vid,)).fetchall()])


def purge_email(c, email: str) -> int:
    return purge(c, [r["id"] for r in c.execute("SELECT id FROM candidate_trash WHERE lower(trim(email))=?", (email,)).fetchall()])


def purge_expired() -> int:
    cutoff = (_now() - timedelta(days=days())).strftime("%Y-%m-%d %H:%M:%S")
    with db.conn() as c:
        return purge(c, [r["id"] for r in c.execute("SELECT id FROM candidate_trash WHERE deleted_at < ?", (cutoff,)).fetchall()])
