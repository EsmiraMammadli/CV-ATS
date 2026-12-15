"""Real calendar contract on an explicitly designated staging user's test calendars."""
import argparse
import os
import sys
import secrets
from datetime import timedelta
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import db
import calsync
import autoflow
import hiring

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("provider", choices=("google","microsoft"))
    parser.add_argument("--hr", required=True)
    parser.add_argument("--test-calendar-account", required=True)
    args = parser.parse_args()
    if os.getenv("ATS_PROVIDER_STAGING") != "1":
        raise ValueError("Isolated provider staging required")
    with db.conn() as c:
        row = c.execute("SELECT u.id,l.account_email FROM calendar_links l JOIN users u ON u.id=l.user_id "
                        "WHERE u.active=1 AND u.role IN ('admin','hr') AND lower(u.username)=lower(?) AND l.provider=?",
                        (args.hr,args.provider)).fetchone()
    if not row or not row["account_email"] or row["account_email"].casefold()!=args.test_calendar_account.casefold():
        raise ValueError("Dedicated test calendar identity mismatch")
    uid = row["id"]
    slot = autoflow.find_slot(uid,45)
    if not slot: raise RuntimeError("No free slot")
    start = slot-timedelta(hours=hiring.TZ_OFFSET)
    event = calsync.create_event(uid,args.provider,"[ATS TEST] Synthetic interview",start,45,key=secrets.token_hex(16))
    try:
        if not calsync.busy_at(uid,start,45): raise RuntimeError("Created event not busy")
    finally:
        calsync.delete_event(uid,args.provider,event)
    if calsync.busy_at(uid,start,45): raise RuntimeError("Slot still busy after deletion")
    print("Refresh, slot selection, create, busy check, delete and release passed")
if __name__ == "__main__":
    try: main()
    except Exception as exc: sys.exit("Calendar test incomplete: "+type(exc).__name__)
