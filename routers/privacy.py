"""Public privacy requests and HR privacy administration endpoints."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import privacy

router = APIRouter(tags=["privacy"])


class PrivacyRequestIn(BaseModel):
    kind: str
    email: str
    website: str = ""


class TokenIn(BaseModel):
    token: str


def _main():
    import main
    return main


@router.post("/api/public/privacy/request")
def public_privacy_request(body: PrivacyRequestIn, request: Request):
    m = _main()
    if not m.limiter.hit(f"priv-ip:{m.client_ip(request)}", 5, 3600):
        raise HTTPException(429, "Çox cəhd edildi. Bir az sonra yenidən yoxlayın")
    if not body.website:
        try:
            privacy.request_erasure(body.kind, body.email)
        except ValueError as e:
            raise HTTPException(400, str(e))
    return {"ok": True}


@router.post("/api/public/privacy/confirm")
def public_privacy_confirm(body: TokenIn, request: Request):
    m = _main()
    if not m.limiter.hit(f"priv-conf:{m.client_ip(request)}", 20, 3600):
        raise HTTPException(429, "Çox cəhd edildi")
    result = privacy.confirm_request(body.token)
    if not result:
        raise HTTPException(400, "Link etibarsızdır, vaxtı keçib və ya artıq istifadə olunub")
    return result


@router.get("/api/public/talent-consent/{token}")
def public_talent_info(token: str, request: Request):
    m = _main()
    if not m.limiter.hit(f"consent-ip:{m.client_ip(request)}", 60, 3600):
        raise HTTPException(429, "Çox cəhd edildi")
    info = privacy.consent_info(token)
    if not info:
        raise HTTPException(404, "Link etibarsızdır və ya vaxtı keçib")
    return info


@router.post("/api/public/talent-consent/{token}")
def public_talent_accept(token: str, request: Request):
    m = _main()
    if not m.limiter.hit(f"consent-ip:{m.client_ip(request)}", 60, 3600):
        raise HTTPException(429, "Çox cəhd edildi")
    if not privacy.accept_consent(token):
        raise HTTPException(404, "Link etibarsızdır və ya vaxtı keçib")
    return {"ok": True, "days": privacy.talent_days()}


@router.get("/api/privacy/requests")
def privacy_requests(request: Request):
    m = _main()
    m.require_staff(request)
    with m.db.conn() as c:
        return privacy.list_requests(c)


@router.post("/api/privacy/requests/{rid}/execute")
def privacy_execute(rid: int, request: Request):
    m = _main()
    m.require_staff(request)
    try:
        return privacy.execute_request(rid, m.actor(request))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/api/privacy/requests/{rid}/dismiss")
def privacy_dismiss(rid: int, request: Request):
    m = _main()
    m.require_staff(request)
    try:
        privacy.dismiss_request(rid, m.actor(request))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}
