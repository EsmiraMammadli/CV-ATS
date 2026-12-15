"""IMAP mailbox status and manual polling endpoints."""
from fastapi import APIRouter, HTTPException, Request

import inbox

router = APIRouter(tags=["mailbox"])


def _main():
    import main
    return main


@router.get("/api/mailbox/status")
def mailbox_status(request: Request):
    m = _main()
    m.require_staff(request)
    return {**inbox.status(), "log": inbox.recent_log(20) if inbox.configured() else []}


@router.post("/api/mailbox/poll")
def mailbox_poll(request: Request):
    m = _main()
    m.require_staff(request)
    if not m.limiter.hit(f"mailbox-poll:{m.actor(request)}", 6, 600):
        raise HTTPException(429, "Çox tez-tez yoxlanılır. Bir az gözləyin")
    result = inbox.poll(f"email-idxal ({m.actor(request)})")
    if not result.get("ok"):
        raise HTTPException(400, result.get("error") or "Email qutusu yoxlanmadı")
    return result
