"""Single-owner priority processing; failed events stay ahead of later events."""
import queue
import sqlite3


class RiskPump:
    def __init__(self,engine,feed):
        self.engine=engine;self.feed=feed;self.retry=None;self.failures=0

    def one(self,timeout=0):
        try:q=self.retry if self.retry is not None else self.feed.risk.get(timeout=timeout)
        except queue.Empty:return False
        try:self.engine.active_update(q)
        except sqlite3.Error:
            self.engine.db.rollback();self.retry=q;self.failures+=1
            raise
        self.retry=None
        return True

    def drain(self,limit=256):
        for _ in range(limit):
            if not self.one():break
