"""Database-wide writer lock held by the open writing transaction; design in docs/d1-backend.md."""

import time
import uuid

from .dbapi_errors import OperationalError

LOCK_TABLE = "_dcf_lock"
SETUP = [
    (
        f"CREATE TABLE IF NOT EXISTS {LOCK_TABLE} "
        "(id INTEGER PRIMARY KEY CHECK (id = 1), owner TEXT, expires INTEGER, tx TEXT, stmt INTEGER)",
        [],
    ),
    (f"INSERT OR IGNORE INTO {LOCK_TABLE} (id) VALUES (1)", []),
]
# `tx` is set only while a logged statement runs: it is what the undo triggers test.
GATE_OFF = (f"UPDATE {LOCK_TABLE} SET tx = NULL, stmt = NULL", [])

_LOCKED = "_dcf_locked"
_NOW = "CAST(strftime('%s', 'now') AS INTEGER)"
_FIRST_DELAY, _MAX_DELAY = 0.02, 0.5


class LockLost(OperationalError):
    """The lease ran out and another request rolled this transaction back."""


def guard(tx, held):
    """A statement that fails, and with it its batch, unless `tx` may write.

    A bad JSON path is the one runtime error whose message SQLite lets a SELECT choose.
    """
    allowed = "owner = ?" if held else "owner IS NULL OR owner = ?"
    return (
        f"SELECT CASE WHEN {allowed} THEN 0 ELSE json_extract('{{}}', '{_LOCKED}' || quote(owner)) END "
        f"FROM {LOCK_TABLE}",
        [tx],
    )


def hold(tx, lease):
    return (f"UPDATE {LOCK_TABLE} SET owner = ?, expires = {_NOW} + {int(lease)}", [tx])


def gate_on(tx, stmt):
    return (f"UPDATE {LOCK_TABLE} SET tx = ?, stmt = {int(stmt)}", [tx])


def release(tx):
    return (
        f"UPDATE {LOCK_TABLE} SET owner = NULL, expires = NULL, tx = NULL, stmt = NULL WHERE owner = ?",
        [tx],
    )


class WriterLock:
    """Runs batches under the lock, waiting for whoever holds it.

    `recover(tx)` is called holding an expired lock as `tx`; it must undo the dead transaction
    and release.
    """

    def __init__(self, driver, recover):
        self.driver = driver
        self.recover = recover

    def run(self, tx, held, statements):
        """Run one atomic batch; `held` means `tx` took the lock earlier and must still have it."""
        deadline = time.monotonic() + self.driver.lock_timeout
        delay = _FIRST_DELAY
        while True:
            try:
                return self.driver.run_batch([guard(tx, held), *statements])[1:]
            except OperationalError as exc:
                message = str(exc)
                if f"no such table: {LOCK_TABLE}" in message:
                    self.driver.run_batch(SETUP)
                    continue
                if _LOCKED not in message:
                    raise
            if held:
                raise LockLost(
                    "transaction rolled back: it held the write lock for longer than transaction_lease"
                )
            if self._take_over_expired():
                continue
            if time.monotonic() >= deadline:
                raise OperationalError("database is locked")
            self.driver.pause(delay)
            delay = min(delay * 2, _MAX_DELAY)

    def _take_over_expired(self):
        tx = uuid.uuid4().hex
        sql, binds = hold(tx, self.driver.lock_lease)
        _, changed = self.driver.run_batch(
            [
                (f"{sql} WHERE owner IS NOT NULL AND expires < {_NOW}", binds),
                ("SELECT changes()", []),
            ]
        )
        if not changed[1][0][0]:
            return False
        self.recover(tx)
        return True
