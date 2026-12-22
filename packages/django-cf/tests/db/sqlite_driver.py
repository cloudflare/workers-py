"""In-process stand-in for a Cloudflare binding, backed by the stdlib sqlite3 module."""

import sqlite3
import time

from django_cf.db.dbapi_errors import translate


class SQLiteDriver:
    """Implements the driver contract of django_cf.db.dbapi with D1's batch semantics."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.undo_ready = False
        self.lock_timeout, self.lock_lease = 0.1, 30
        self.batches = []
        self.on_pause = None

    def pause(self, seconds):
        time.sleep(seconds)
        if self.on_pause:
            self.on_pause()

    def _execute(self, sql, binds):
        cursor = self.db.execute(sql, binds)
        columns = [column[0] for column in cursor.description or ()]
        return columns, [tuple(row) for row in cursor.fetchall()]

    def run_read(self, sql, binds):
        try:
            return self._execute(sql, binds)
        except sqlite3.Error as exc:
            raise translate(exc) from exc

    def run_batch(self, statements):
        self.batches.append([sql for sql, _ in statements])
        self.db.execute("BEGIN")
        try:
            results = [self._execute(sql, binds) for sql, binds in statements]
            self.db.execute("COMMIT")
        except sqlite3.Error as exc:
            self.db.execute("ROLLBACK")
            raise translate(exc) from exc
        return results
