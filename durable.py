"""Persistent retry queue. Single application worker recommended."""
import time, json, logging, threading, os
import db
DELAYS=(60,300,900)

def _fernet():
    import base64, hashlib
    from cryptography.fernet import Fernet
    import auth
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"operation-queue:"+auth.load_secret(db.DB_PATH).encode()).digest()))

def seal(text):
    """Növbədəki məktub mətni (içində birdəfəlik link ola bilər) bazada şifrəli saxlanır."""
    return _fernet().encrypt(text.encode()).decode() if text else ""

def unseal(blob):
    if not blob: return ""
    from cryptography.fernet import InvalidToken
    try: return _fernet().decrypt(blob.encode()).decode()
    except InvalidToken: return ""

def enqueue(c, key, kind, payload, delay=0):
    if payload.get('body'):
        payload={**payload,'body':seal(payload['body']),'enc':1}
    c.execute('INSERT INTO operation_queue(op_key,kind,payload,due) VALUES(?,?,?,?) ON CONFLICT(op_key) DO NOTHING',(key,kind,json.dumps(payload),time.time()+delay))

_kick_lock = threading.Lock()

def kick():
    """Növbəni dərhal boşaldır (lifespan işçisi 2 san. gözləməsin; worker işləmirsə də əməliyyat itməsin)."""
    if not _kick_lock.acquire(blocking=False): return
    def _drain():
        try:
            time.sleep(0.2)
            for _ in range(20):
                if not run_once(): break
        except Exception: logging.exception('operation queue kick')
        finally: _kick_lock.release()
    threading.Thread(target=_drain,daemon=True).start()

def queue_calendar(c, fn, sid):
    enqueue(c, f"calendar:{fn.__name__}:{sid}", fn.__name__, {"sid":sid})


def calendar(fn, sid):
    with db.conn() as c:
        queue_calendar(c, fn, sid)
    kick()

def run_once():
    import fcntl
    import oracle_storage

    if not oracle_storage.enabled():
        return _run_once(False)

    import backup

    lock_path = os.path.join(
        backup._dir(), ".oracle-worker.lock"
    )

    with open(lock_path, "a+b") as lock:
        os.chmod(lock_path, 0o600)

        try:
            fcntl.flock(
                lock.fileno(),
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except BlockingIOError:
            # Oracle worker is busy. Other jobs may continue.
            return _run_once(False)

        try:
            return _run_once(True)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _run_once(allow_oracle=False):
    import mailer, calsync
    now=time.time()
    lease=now+600
    with db.conn() as c:
        import oracle_storage
        if allow_oracle and oracle_storage.enabled():
            row=c.execute("SELECT * FROM operation_queue WHERE state='pending' AND due<=? ORDER BY due,id LIMIT 1",(now,)).fetchone()
        else:
            row=c.execute("SELECT * FROM operation_queue WHERE state='pending' AND due<=? AND kind<>'oracle_backup' ORDER BY due,id LIMIT 1",(now,)).fetchone()
        if not row: return False
        if not c.execute("UPDATE operation_queue SET due=? WHERE id=? AND state='pending' AND due<=?",(lease,row['id'],now)).rowcount: return False
    p=json.loads(row['payload']); error=None
    try:
        if p.get("enc"):
            p["body"] = unseal(p.get("body", ""))
            if not p["body"]:
                raise ValueError("Encrypted queue body unavailable")
        if row['kind']=='email':
            with db.conn() as c:
                m=c.execute('SELECT * FROM outbox WHERE id=?',(p['mid'],)).fetchone()
            if m and m['status']=='failed':
                with db.conn() as c:
                    candidate=c.execute('SELECT stage FROM candidates WHERE id=?',(m['candidate_id'],)).fetchone()
                    valid=bool(candidate)
                    if m["kind"] in mailer.HR_NOTICES:
                        valid = valid and bool(c.execute("SELECT 1 FROM users WHERE active=1 AND email_verified=1 AND lower(email)=lower(?) AND role IN ('admin','hr')", (m["to_email"],)).fetchone())
                    if m['kind']=='candidate_offer':
                        import hashlib, re
                        token=re.search(r'offer\.html\?token=([\w-]+)',p.get('body',''))
                        offer=c.execute("SELECT id FROM offer_responses WHERE token_hash=? AND status='pending' AND deadline_at>datetime('now')",(hashlib.sha256(token.group(1).encode()).hexdigest(),)).fetchone() if token else None
                        valid=valid and candidate['stage']=='Offer' and bool(offer)
                    elif m['kind']=='candidate_rejected': valid=valid and candidate['stage']=='Rejected'
                    elif m['kind']=='reschedule_confirmed': valid=valid and bool(c.execute("SELECT 1 FROM schedules WHERE candidate_id=? AND status='booked'",(m['candidate_id'],)).fetchone())
                    elif m['kind']=='invite':
                        import re
                        token=re.search(r'schedule\.html\?token=([\w-]+)',m['body'])
                        valid=valid and bool(token and c.execute("SELECT id FROM schedules WHERE token=? AND status='open' AND expires_at>datetime('now')",(token.group(1),)).fetchone())
                if not valid:
                    with db.conn() as c: c.execute("UPDATE outbox SET status='superseded' WHERE id=?",(p['mid'],))
                else:
                    with db.conn() as c:
                        # at-most-once: göndərişdən əvvəl 'sending' kimi tutulur; proses burada ölsə sətir 'uncertain' olur, təkrar getmir
                        got=c.execute("UPDATE outbox SET status='sending',state_at=? WHERE id=? AND status='failed'",(time.time(),p['mid'])).rowcount
                    if got:
                        try:
                            with mailer.msgkey(f"outbox:{p['mid']}"): mailer.send_smtp(m['to_email'],m['subject'],p.get('body') or m['body'])
                        except Exception as exc:
                            with db.conn() as c: c.execute("UPDATE outbox SET status=?,error=? WHERE id=?",(mailer.failure_status(exc),mailer._safe_error(exc),p['mid']))
                            raise
                        with db.conn() as c: c.execute("UPDATE outbox SET status='sent',error=NULL,sent_at=CURRENT_TIMESTAMP WHERE id=? AND status='sending'",(p['mid'],))
        elif row['kind'] == 'oracle_backup':
            import backup
            import oracle_storage

            name = oracle_storage.validate_name(p['name'])

            oracle_storage.upload(
                os.path.join(backup._dir(), name)
            )
        else:
            getattr(calsync,row['kind'])(p['sid'],strict=True)
    except Exception as exc:
        if row['kind'] == 'oracle_backup':
            error = type(exc).__name__
            code = getattr(exc, 'status', None)
            if isinstance(code, int):
                error += f' HTTP {code}'
        else:
            error=type(exc).__name__+': '+str(exc)[:150]
    with db.conn() as c:
        n=row['attempts']+1
        if row["kind"] == "oracle_backup":
            import oracle_storage
            try:
                delays = oracle_storage.retry_delays()
            except ValueError:
                delays = DELAYS
        else:
            delays = DELAYS[1:] if row["kind"] == "email" else DELAYS
        if error and n<=len(delays):
            c.execute("UPDATE operation_queue SET attempts=?,due=?,error=? WHERE id=? AND state='pending' AND due=?",(n,time.time()+delays[n-1],error,row['id'],lease))
        else:
            changed = c.execute("UPDATE operation_queue SET state=?,attempts=?,error=?,payload=? WHERE id=? AND state='pending' AND due=?",('failed' if error else 'done',n,error,'{}',row['id'],lease)).rowcount
    if error and n > len(delays) and changed:
        logging.getLogger(__name__).error('ats_operation_failed_%s', row['kind'])
    return True

def loop(stop):
    last_reap=0
    while not stop.is_set():
        try:
            if time.time()-last_reap>60:
                last_reap=time.time()
                import mailer; mailer.reap_stale()
            if run_once(): continue
        except Exception: logging.exception('operation queue')
        stop.wait(2)
