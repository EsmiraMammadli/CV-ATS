import json

import db
import semantic


def test_profile_text_uses_profile_fields_not_direct_identifiers():
    profile = {
        "full_name": "Test Candidate", "email": "person@example.com", "phone": "+994501234567",
        "address": "Baku", "years_experience": 4,
        "skills": ["Python", "PostgreSQL"], "education": ["Computer Science"],
        "work_experience": ["Backend developer"],
    }
    text = semantic.profile_text(profile)
    assert "Python" in text and "4" in text
    assert "Test Candidate" not in text
    assert "person@example.com" not in text
    assert "+994501234567" not in text
    assert "Baku" not in text


def test_cosine_similarity():
    assert semantic.cosine_similarity([1, 0], [1, 0]) == 1
    assert semantic.cosine_similarity([1, 0], [0, 1]) == 0
    assert semantic.cosine_similarity([1, 0], [-1, 0]) == -1
    assert semantic.cosine_similarity([1], [1, 2]) == 0


def _seed_consented_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATABASE_URL", "")
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "semantic.db"))
    db.init()
    with db.conn() as c:
        vid = c.execute(
            "INSERT INTO vacancies(title, criteria_json) VALUES(?,?)",
            ("Backend developer", "{}"),
        ).lastrowid
        cid = c.execute(
            "INSERT INTO candidates(vacancy_id, filename, extracted_json, status, talent_consent_at, talent_until, crossborder_consent_at) "
            "VALUES(?,?,?,?,CURRENT_TIMESTAMP,datetime('now','+365 days'),CURRENT_TIMESTAMP)",
            (vid, "cv.pdf", json.dumps({"skills": ["Python", "SQL"], "years_experience": 5}), "done"),
        ).lastrowid
    return cid


def test_embedding_is_stored_only_for_active_talent_consent(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("SEMANTIC_SEARCH_ENABLED", "1")
    cid = _seed_consented_candidate(tmp_path, monkeypatch)
    monkeypatch.setattr(semantic, "embed_profile", lambda text: [0.5, 0.5])
    assert semantic.upsert_candidate_embedding(cid)
    with db.conn() as c:
        row = c.execute("SELECT embedding_json FROM candidate_embeddings WHERE candidate_id=?", (cid,)).fetchone()
        assert json.loads(row["embedding_json"]) == [0.5, 0.5]
        c.execute("UPDATE candidates SET talent_consent_at=NULL, talent_until=NULL WHERE id=?", (cid,))
    assert not semantic.upsert_candidate_embedding(cid)
    with db.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM candidate_embeddings WHERE candidate_id=?", (cid,)).fetchone()[0] == 0


def test_talent_search_only_returns_active_consent(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("SEMANTIC_SEARCH_ENABLED", "1")
    cid = _seed_consented_candidate(tmp_path, monkeypatch)
    monkeypatch.setattr(semantic, "embed_query", lambda text: [1.0, 0.0])
    with db.conn() as c:
        c.execute(
            "INSERT INTO candidate_embeddings(candidate_id, model, content_hash, embedding_json) VALUES(?,?,?,?)",
            (cid, semantic.MODEL, "hash", "[1.0,0.0]"),
        )
    results = semantic.search_talent("Python developer")
    assert len(results) == 1 and results[0][0]["id"] == cid and results[0][1] == 1
    with db.conn() as c:
        c.execute("UPDATE candidates SET talent_until='2000-01-01 00:00:00' WHERE id=?", (cid,))
    assert semantic.search_talent("Python developer") == []
