"""DB-API style connection and cursor over a Cloudflare SQLite binding; see docs/d1-backend.md.

The `driver` is the Django DatabaseWrapper, which provides:
    run_read(sql, binds) -> (columns, rows)
    run_batch([(sql, binds), ...]) -> [(columns, rows), ...]   (all-or-nothing)
    pause(seconds)
    undo_ready                                                   (bool cache flag)
    lock_timeout, lock_lease                                     (seconds)
"""

import uuid
from contextlib import contextmanager

from . import sqlconv
from .cursor import Cursor
from .dbapi_errors import (  # noqa: F401
    DatabaseError,
    DataError,
    Error,
    IntegrityError,
    InterfaceError,
    InternalError,
    NotSupportedError,
    OperationalError,
    ProgrammingError,
)
from .held_writes import HeldWrites
from .lock import GATE_OFF, LockLost, gate_on, hold
from .undo import DEFER_FOREIGN_KEYS, UndoLog, drop_triggers

apilevel = "2.0"
threadsafety = 1
paramstyle = "format"
Binary = memoryview

# As text: a rowid can exceed what a JavaScript number holds.
_CHANGES = ("SELECT changes(), CAST(last_insert_rowid() AS TEXT)", [])


class Connection:
    def __init__(self, driver, emulate_transactions=True):
        self.driver = driver
        self.autocommit = True
        self.undo = UndoLog(driver) if emulate_transactions else None
        self.savepoints = {}
        self.held = HeldWrites()
        self.hold_violations = False
        self._queue = None
        self._queue_writes = False
        self._schema_changing = False
        self._start_transaction()

    def _start_transaction(self):
        self.tx = uuid.uuid4().hex
        self.stmt_no = 0
        self.locked = False
        self.savepoints.clear()
        self.held.clear()

    def cursor(self):
        return Cursor(self)

    def close(self):
        if not self.autocommit:
            self.rollback()

    def set_autocommit(self, autocommit):
        if autocommit and not self.autocommit:
            self.commit()
        self.autocommit = autocommit

    def commit(self):
        self.apply_held(strict=True)
        if self.locked:
            self.undo.commit(self.tx)
        self._start_transaction()

    def rollback(self):
        try:
            if self.locked:
                self.undo.rollback_and_release(self.tx)
        except LockLost:
            pass  # Whoever took the lock over has already rolled this transaction back.
        finally:
            self._start_transaction()

    def savepoint(self, sid):
        self.savepoints[sid] = (self.stmt_no, self.held.mark())

    def _savepoint_mark(self, sid):
        try:
            return self.savepoints[sid]
        except KeyError:
            raise OperationalError(f"no such savepoint: {sid}") from None

    def savepoint_rollback(self, sid):
        stmt_no, held_mark = self._savepoint_mark(sid)
        if self.stmt_no > stmt_no:
            self.undo.rollback(self.tx, stmt_no)
        self.held.rollback(held_mark, stmt_no)

    def savepoint_release(self, sid):
        self._savepoint_mark(sid)
        del self.savepoints[sid]

    def lock(self):
        """Take the writer lock now rather than at the first write; no-op outside a transaction."""
        if self.undo and not self.autocommit and not self.locked:
            self._write([])

    def install_undo_triggers(self):
        if self.undo:
            self.undo.install()

    def _write(self, statements):
        """Run statements as one batch under the writer lock, logged if in a transaction."""
        try:
            return self._write_locked(statements)
        finally:
            if self._schema_changing:
                self._schema_changing = self.driver.undo_ready = False

    def _write_locked(self, statements):
        if not self.undo:
            return self.driver.run_batch(statements)
        if self.autocommit:
            return self.undo.lock.run(self.tx, False, statements)
        self.undo.install()
        stmt_no = self.stmt_no + 1
        batch = [
            hold(self.tx, self.driver.lock_lease),
            gate_on(self.tx, stmt_no),
            *statements,
            GATE_OFF,
        ]
        results = self.undo.lock.run(self.tx, self.locked, batch)
        self.locked, self.stmt_no = True, stmt_no
        return results[2:-1]

    @contextmanager
    def deferred_batch(self, queue_writes=False):
        """Group statements into one atomic batch with foreign keys deferred.

        By default only DROP TABLE is held back, so tables can go together with their dependants;
        with `queue_writes` every write and DDL statement is. Any statement that is not queued
        flushes the queue first, so reads stay current and errors surface where they are caused.
        """
        outermost = self._queue is None
        outer_queue_writes = self._queue_writes
        if outermost:
            self._queue = []
        self._queue_writes = outer_queue_writes or queue_writes
        try:
            yield
            if outermost or queue_writes:
                self.flush()
        finally:
            self._queue_writes = outer_queue_writes
            if outermost:
                self._queue = None

    def flush(self):
        if self._queue:
            queued = [DEFER_FOREIGN_KEYS, *self._queue]
            self._queue.clear()
            self._write(queued)

    def discard_queue(self):
        if self._queue:
            self._queue.clear()

    def apply_held(self, strict):
        """Write the held rows together; if some reference is still missing, raise if `strict`."""
        pending = self.held.pending()
        if not pending:
            return
        try:
            self._write([DEFER_FOREIGN_KEYS, *(entry.statement for entry in pending)])
        except (IntegrityError, OperationalError) as exc:
            if not self.held.is_violation(exc):
                raise
            if strict:
                raise IntegrityError(
                    "FOREIGN KEY constraint failed: a row written while checks were disabled"
                ) from exc
            self.held.failed()
        else:
            self.held.applied(self.stmt_no)

    def _ddl_statements(self, sql, statement):
        self._schema_changing = True
        altered = sqlconv.altered_table(sql) if self.undo else None
        return [*(drop_triggers(altered) if altered else ()), statement]

    def _read(self, sql, binds):
        if self.held.worth_retrying():
            self.apply_held(strict=False)
        columns, rows = self.driver.run_read(sql, binds)
        inexact = sqlconv.inexact_columns(rows)
        if inexact and sqlconv.is_query(sql):
            _, rows = self.driver.run_read(
                sqlconv.with_integers_as_text(sql, len(columns), inexact), binds
            )
            rows = sqlconv.restore_integers(rows, inexact)
        return columns, rows

    def run(self, sql, params):
        """Execute one statement; return (columns, rows, rowcount, lastrowid)."""
        kind = sqlconv.classify(sql)
        statement = sqlconv.convert(sql, params)
        statements = (
            self._ddl_statements(sql, statement) if kind == sqlconv.DDL else [statement]
        )
        if self._queue is not None:
            queued = (
                kind != sqlconv.READ
                if self._queue_writes
                else sqlconv.is_drop_table(sql)
            )
            if queued:
                self._queue.extend(statements)
                return [], [], -1, None
            self.flush()
        if kind == sqlconv.READ:
            return *self._read(*statement), -1, None
        if kind == sqlconv.DDL:
            return *self._write(statements)[-1], -1, None
        try:
            result, counts = self._write([statement, _CHANGES])
        except IntegrityError as exc:
            if not self.hold_violations or not self.held.can_hold(sql, exc):
                raise
            self.held.add(statement)
            return [], [], 1, None
        self.held.wrote()
        columns, returned = result
        changes, last_row_id = counts[1][0]
        return (
            columns,
            sqlconv.restore_integers(returned, range(len(columns))),
            changes,
            int(last_row_id),
        )


def connect(driver, emulate_transactions=True):
    return Connection(driver, emulate_transactions)
