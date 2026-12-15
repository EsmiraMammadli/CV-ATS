import datetime
import pytest
import db, durable, workhours

def test_workhours(monkeypatch):
    monkeypatch.setenv('HR_WORK_DAYS','0,1,2,3,4')
    monkeypatch.setenv('HR_WORK_START','09:00')
    monkeypatch.setenv('HR_WORK_END','18:00')
    workhours.validate(datetime.datetime(2026,12,7,9),45)
    for d in (datetime.datetime(2026,12,6,10),datetime.datetime(2026,12,7,17,30)):
        with pytest.raises(Exception): workhours.validate(d,45)

def test_queue_unique(monkeypatch,tmp_path):
    monkeypatch.setattr(db,'DB_PATH',str(tmp_path/'test.db'))
    monkeypatch.setattr(db,'DATABASE_URL','')
    db.init()
    with db.conn() as c:
        durable.enqueue(c,'test','sync_booking',{'sid':1})
        durable.enqueue(c,'test','sync_booking',{'sid':1})
        assert c.execute('SELECT COUNT(*) AS n FROM operation_queue').fetchone()['n']==1
