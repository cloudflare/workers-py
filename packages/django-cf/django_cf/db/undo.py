"""Trigger-maintained undo log that emulates transactions; design in docs/d1-backend.md."""

import logging

from .dbapi_errors import IntegrityError, OperationalError
from .lock import LOCK_TABLE, WriterLock, hold, release
from .lock import SETUP as LOCK_SETUP

PREFIX = "_dcf_"
LOG_TABLE = "_dcf_undo"
TRIGGER_PREFIX = "_dcf_undo_"
INTERNAL_TABLE_PREFIXES = (PREFIX, "sqlite_", "_cf_")
ROLLBACK_CHUNK = 500
# Marks rows whose replay failed; they are kept for inspection and never retried.
UNRECOVERABLE = "unrecoverable"

DEFER_FOREIGN_KEYS = ("PRAGMA defer_foreign_keys = on", [])

logger = logging.getLogger("django.db.backends")

_SCHEMA_QUERY = f"""
SELECT 'table', m.name, m.sql, p.name
FROM sqlite_master m LEFT JOIN pragma_table_info(m.name) p
WHERE m.type = 'table' AND substr(m.name, 1, 4) <> '_cf_' AND substr(m.name, 1, 7) <> 'sqlite_'
UNION ALL
SELECT 'trigger', name, sql, NULL FROM sqlite_master
WHERE type = 'trigger' AND substr(name, 1, {len(TRIGGER_PREFIX)}) = '{TRIGGER_PREFIX}'
"""
_SETUP = [
    *LOCK_SETUP,
    (
        f"CREATE TABLE IF NOT EXISTS {LOG_TABLE} "
        "(seq INTEGER PRIMARY KEY, tx TEXT NOT NULL, stmt INTEGER NOT NULL, sql TEXT NOT NULL)",
        [],
    ),
    (f"CREATE INDEX IF NOT EXISTS {LOG_TABLE}_tx ON {LOG_TABLE} (tx, stmt)", []),
]


def is_internal_table(name):
    return name.startswith(INTERNAL_TABLE_PREFIXES)


def _ident(name):
    return '"{}"'.format(name.replace('"', '""'))


def _literal(text):
    return "'{}'".format(text.replace("'", "''"))


def drop_triggers(table):
    """Statements removing a table's undo triggers, which would otherwise block ALTER TABLE."""
    return [
        (f"DROP TRIGGER IF EXISTS {_ident(f'{TRIGGER_PREFIX}{table}_{suffix}')}", [])
        for suffix in "iud"
    ]


def trigger_sql(table, columns):
    """Return {trigger name: CREATE TRIGGER sql} recording the inverse of every row change."""
    target = _ident(table)
    quoted_old = [f"quote(old.{_ident(c)})" for c in columns]
    assignments = " || ',' || ".join(
        f"{_literal(_ident(c) + '=')} || {value}"
        for c, value in zip(columns, quoted_old, strict=False)
    )
    column_list = ",".join(["rowid", *map(_ident, columns)])
    undo = {
        "i": (
            "AFTER INSERT",
            f"{_literal(f'DELETE FROM {target} WHERE rowid=')} || new.rowid",
        ),
        "u": (
            "AFTER UPDATE",
            f"{_literal(f'UPDATE {target} SET ')} || {assignments} || ' WHERE rowid=' || new.rowid",
        ),
        "d": (
            "BEFORE DELETE",
            f"{_literal(f'INSERT INTO {target}({column_list}) VALUES(')} || "
            + " || ',' || ".join(["old.rowid", *quoted_old])
            + " || ')'",
        ),
    }
    triggers = {}
    for suffix, (event, expression) in undo.items():
        name = f"{TRIGGER_PREFIX}{table}_{suffix}"
        triggers[name] = (
            f"CREATE TRIGGER {_ident(name)} {event} ON {target} "
            f"WHEN (SELECT tx FROM {LOCK_TABLE}) IS NOT NULL BEGIN "
            f"INSERT INTO {LOG_TABLE} (tx, stmt, sql) SELECT tx, stmt, {expression} FROM {LOCK_TABLE}; END"
        )
    return triggers


def _has_rowid(create_sql):
    sql = (create_sql or "").upper()
    return not sql.startswith("CREATE VIRTUAL") and "WITHOUT ROWID" not in sql


class UndoLog:
    def __init__(self, driver):
        self.driver = driver
        self.lock = WriterLock(driver, self._recover)

    def install(self):
        """Make the undo triggers match the current schema; cached on the driver until DDL runs."""
        if self.driver.undo_ready:
            return
        _, rows = self.driver.run_read(_SCHEMA_QUERY, [])
        tables, existing = {}, {}
        for kind, name, sql, column in rows:
            if kind == "trigger":
                existing[name] = sql
            elif not is_internal_table(name) and _has_rowid(sql) and column is not None:
                tables.setdefault(name, []).append(column)
        expected = {}
        for table, columns in tables.items():
            expected.update(trigger_sql(table, columns))
        present = {name for kind, name, _, _ in rows if kind == "table"}
        statements = [] if {LOCK_TABLE, LOG_TABLE} <= present else list(_SETUP)
        statements += [
            (f"DROP TRIGGER {_ident(n)}", [])
            for n, sql in existing.items()
            if expected.get(n) != sql
        ]
        statements += [
            (sql, []) for n, sql in expected.items() if existing.get(n) != sql
        ]
        if statements:
            self.driver.run_batch(statements)
        self.driver.undo_ready = True

    def commit(self, tx):
        self.lock.run(
            tx, True, [(f"DELETE FROM {LOG_TABLE} WHERE tx = ?", [tx]), release(tx)]
        )

    def rollback(self, tx, after_stmt):
        """Undo what `tx` logged after statement `after_stmt`, keeping the lock."""
        self._replay(tx, f"tx = ? AND stmt > {int(after_stmt)}", [tx], [])

    def rollback_and_release(self, tx):
        self._replay(tx, "tx = ?", [tx], [release(tx)])

    def _recover(self, tx):
        """Undo a dead transaction. Under the lock, every live row in the log belongs to it."""
        try:
            self._replay(tx, "tx <> ?", [UNRECOVERABLE], [release(tx)])
        except (IntegrityError, OperationalError) as exc:
            # Anything else (network, lost lock) is worth another try once this lease expires.
            if (
                not isinstance(exc, IntegrityError)
                and "SQLITE_" not in str(exc)
                and "internal error" not in str(exc)
            ):
                raise
            # Holding every later write hostage to one bad row would be worse than keeping it aside.
            logger.exception(
                "Could not roll back an abandoned transaction; its undo rows stay in %s",
                LOG_TABLE,
            )
            set_aside = (
                f"UPDATE {LOG_TABLE} SET tx = ? WHERE tx <> ?",
                [UNRECOVERABLE, UNRECOVERABLE],
            )
            self.lock.run(tx, True, [set_aside, release(tx)])

    def _replay(self, tx, where, binds, finish):
        """Run logged SQL newest first in atomic chunks as lock holder `tx`; `finish` joins the last."""
        while True:
            _, rows = self.driver.run_read(
                f"SELECT seq, sql FROM {LOG_TABLE} WHERE {where} ORDER BY seq DESC LIMIT {ROLLBACK_CHUNK}",
                binds,
            )
            last = len(rows) < ROLLBACK_CHUNK
            statements = [
                hold(tx, self.driver.lock_lease),
                DEFER_FOREIGN_KEYS,
                *((sql, []) for _, sql in rows),
            ]
            if rows:
                statements.append(
                    (
                        f"DELETE FROM {LOG_TABLE} WHERE {where} AND seq >= {int(rows[-1][0])}",
                        binds,
                    )
                )
            if last:
                statements += finish
            if rows or finish:
                self.lock.run(tx, True, statements)
            if last:
                return
