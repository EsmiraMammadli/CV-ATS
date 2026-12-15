"""Consent-gated talent-pool semantic search endpoints."""
from fastapi import APIRouter, HTTPException, Request

import semantic

router = APIRouter(tags=["talent-search"])


def _main():
    import main
    return main


def _check(request: Request):
    m = _main()
    m.require_staff(request)
    if not semantic.enabled():
        raise HTTPException(503, "Semantik axtarış aktiv deyil. GEMINI_API_KEY və SEMANTIC_SEARCH_ENABLED parametrlərini yoxlayın")
    if not m.limiter.hit(f"semantic:{m.actor(request)}", 60, 600):
        raise HTTPException(429, "Axtarış limiti dolub. Bir az sonra yenidən cəhd edin")
    return m


def _payload(matches, m):
    return {"items": [{"candidate": m.row_to_candidate(row), "vacancy_title": row["vacancy_title"],
                        "similarity": round(score, 4)} for row, score in matches]}


@router.get("/api/talent/search")
def talent_search(query: str, request: Request, limit: int = 20):
    m = _check(request)
    try:
        matches = semantic.search_talent(query, limit=limit)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        m.logger.exception("Talent pool semantik axtarışı uğursuz oldu")
        raise HTTPException(502, f"Semantik axtarış alınmadı: {str(e)[:160]}")
    return _payload(matches, m)


@router.get("/api/candidates/{cid}/similar")
def similar_candidates(cid: int, request: Request, limit: int = 10):
    m = _check(request)
    row = m.get_candidate_row(cid)
    query_text = semantic.profile_text(row["extracted_json"])
    if len(query_text) < 20:
        raise HTTPException(400, "Oxşar namizədlər üçün əvvəlcə CV analiz olunmalıdır")
    try:
        matches = semantic.search_talent(query_text, limit=limit, exclude_id=cid)
    except Exception as e:
        m.logger.exception("Oxşar namizəd axtarışı uğursuz oldu")
        raise HTTPException(502, f"Oxşar namizədlər tapılmadı: {str(e)[:160]}")
    return _payload(matches, m)
