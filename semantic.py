"""Consent-gated semantic talent search using Gemini embeddings.

Only structured, non-contact candidate profile fields are embedded. Results are
restricted to candidates with current, explicit talent-pool consent.
"""
import hashlib
import json
import logging
import math
import os
from datetime import datetime, timezone

import db

log = logging.getLogger(__name__)

MODEL = os.getenv("SEMANTIC_EMBEDDING_MODEL", "gemini-embedding-001")
DIMENSIONS = int(os.getenv("SEMANTIC_EMBEDDING_DIMENSIONS", "768"))


def enabled() -> bool:
    return os.getenv("SEMANTIC_SEARCH_ENABLED", "1") != "0" and bool(os.getenv("GEMINI_API_KEY", "").strip())


def profile_text(extracted_json: str | dict | None) -> str:
    """Build a compact profile without name, email, phone, age, or address."""
    if isinstance(extracted_json, str):
        try:
            data = json.loads(extracted_json or "{}")
        except (TypeError, ValueError):
            data = {}
    else:
        data = extracted_json or {}
    if not isinstance(data, dict):
        return ""

    fields = (
        ("Skills", "skills"),
        ("Professional experience", "work_experience"),
        ("Projects", "projects"),
        ("Education", "education"),
        ("Certifications", "certifications"),
        ("Languages", "languages"),
    )
    parts = []
    years = data.get("years_experience")
    if years not in (None, "", 0, 0.0):
        parts.append(f"Years of professional experience: {years}")
    for label, key in fields:
        values = data.get(key)
        if isinstance(values, list):
            values = [str(v).strip() for v in values if str(v).strip()]
        elif values:
            values = [str(values).strip()]
        else:
            values = []
        if values:
            parts.append(f"{label}: " + "; ".join(values[:30]))
    return "\n".join(parts)[:12000]


def _embed(text: str, task_type: str) -> list[float]:
    if not enabled():
        raise RuntimeError("Semantik axtarış aktiv deyil: GEMINI_API_KEY və SEMANTIC_SEARCH_ENABLED yoxlanmalıdır")
    from google.genai import types
    import analyzer

    import staging_budget
    staging_budget.reserve("embedding", MODEL)
    response = analyzer._get_client().models.embed_content(
        model=MODEL,
        contents=text,
        config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=DIMENSIONS),
    )
    if not getattr(response, "embeddings", None):
        raise RuntimeError("Embedding xidməti boş nəticə qaytardı")
    values = response.embeddings[0].values
    if not values:
        raise RuntimeError("Embedding vektoru boşdur")
    try:
        import ai_usage
        usage = getattr(response, "usage_metadata", None)
        ai_usage.record_usage("google", MODEL, "embedding",
                              getattr(usage, "prompt_token_count", 0) or 0, 0,
                              getattr(response, "response_id", None))
    except Exception:
        pass
    return [float(x) for x in values]


def embed_profile(text: str) -> list[float]:
    return _embed(text, "RETRIEVAL_DOCUMENT")


def embed_query(text: str) -> list[float]:
    return _embed(text, "RETRIEVAL_QUERY")


def upsert_candidate_embedding(candidate_id: int) -> bool:
    """Generate/update a vector only while the candidate's talent consent is active."""
    if not enabled():
        return False
    with db.conn() as c:
        row = c.execute(
            "SELECT id, extracted_json, talent_consent_at, talent_until, crossborder_consent_at, status FROM candidates WHERE id=?",
            (candidate_id,),
        ).fetchone()
        if (not row or not row["talent_consent_at"] or not row["talent_until"]
                or not row["crossborder_consent_at"] or row["status"] != "done"):
            c.execute("DELETE FROM candidate_embeddings WHERE candidate_id=?", (candidate_id,))
            return False
        if row["talent_until"] <= datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"):
            c.execute("DELETE FROM candidate_embeddings WHERE candidate_id=?", (candidate_id,))
            return False
        text = profile_text(row["extracted_json"])
        if len(text) < 20:
            c.execute("DELETE FROM candidate_embeddings WHERE candidate_id=?", (candidate_id,))
            return False
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        existing = c.execute("SELECT content_hash, model FROM candidate_embeddings WHERE candidate_id=?", (candidate_id,)).fetchone()
        if existing and existing["content_hash"] == digest and existing["model"] == MODEL:
            return True

    vector = embed_profile(text)
    with db.conn() as c:
        # Consent may be withdrawn while the external embedding request is running.
        current = c.execute(
            "SELECT extracted_json, talent_consent_at, talent_until, crossborder_consent_at, status FROM candidates WHERE id=?", (candidate_id,)
        ).fetchone()
        if (not current or not current["talent_consent_at"] or not current["talent_until"]
                or not current["crossborder_consent_at"] or current["status"] != "done"
                or current["talent_until"] <= datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                or hashlib.sha256(profile_text(current["extracted_json"]).encode("utf-8")).hexdigest() != digest):
            c.execute("DELETE FROM candidate_embeddings WHERE candidate_id=?", (candidate_id,))
            return False
        c.execute(
            "INSERT INTO candidate_embeddings(candidate_id, model, content_hash, embedding_json, updated_at) "
            "VALUES(?,?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(candidate_id) DO UPDATE SET "
            "model=excluded.model, content_hash=excluded.content_hash, embedding_json=excluded.embedding_json, updated_at=CURRENT_TIMESTAMP",
            (candidate_id, MODEL, digest, json.dumps(vector, separators=(",", ":"))),
        )
    return True


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


def search_talent(query_text: str, limit: int = 20, exclude_id: int | None = None) -> list[tuple[object, float]]:
    """Return active-consent candidates ordered by cosine similarity."""
    query_text = (query_text or "").strip()
    if len(query_text) < 3:
        raise ValueError("Axtarış üçün ən azı 3 simvol yazın")
    query_vector = embed_query(query_text[:2000])
    with db.conn() as c:
        rows = c.execute(
            "SELECT c.*, ce.embedding_json, v.title AS vacancy_title FROM candidate_embeddings ce "
            "JOIN candidates c ON c.id=ce.candidate_id JOIN vacancies v ON v.id=c.vacancy_id "
            "WHERE c.status='done' AND c.talent_consent_at IS NOT NULL AND c.talent_until IS NOT NULL "
            "AND c.talent_until > datetime('now') AND c.crossborder_consent_at IS NOT NULL",
        ).fetchall()
    results = []
    for row in rows:
        if exclude_id is not None and int(row["id"]) == int(exclude_id):
            continue
        try:
            vector = json.loads(row["embedding_json"])
            score = cosine_similarity(query_vector, vector)
        except (TypeError, ValueError, KeyError):
            continue
        results.append((row, score))
    results.sort(key=lambda item: item[1], reverse=True)
    return results[:max(1, min(int(limit), 50))]


def backfill_missing_embeddings(limit: int = 20) -> int:
    """Gradually index previously consented profiles after the feature is enabled."""
    if not enabled():
        return 0
    with db.conn() as c:
        rows = c.execute(
            "SELECT c.id FROM candidates c LEFT JOIN candidate_embeddings ce ON ce.candidate_id=c.id "
            "WHERE c.status='done' AND c.talent_consent_at IS NOT NULL AND c.talent_until > datetime('now') "
            "AND c.crossborder_consent_at IS NOT NULL "
            "AND ce.id IS NULL ORDER BY c.id LIMIT ?", (max(1, min(int(limit), 100)),)
        ).fetchall()
    completed = 0
    for row in rows:
        try:
            completed += int(upsert_candidate_embedding(row["id"]))
        except Exception:
            log.exception("Backfill embedding failed for candidate %s", row["id"])
            break
    return completed


def purge_expired() -> int:
    with db.conn() as c:
        cur = c.execute(
            "DELETE FROM candidate_embeddings WHERE candidate_id IN ("
            "SELECT id FROM candidates WHERE talent_consent_at IS NULL OR talent_until IS NULL "
            "OR crossborder_consent_at IS NULL OR talent_until < datetime('now'))"
        )
        return cur.rowcount
