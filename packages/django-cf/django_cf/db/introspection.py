from django.db.backends.sqlite3.introspection import (
    DatabaseIntrospection as SQLiteDatabaseIntrospection,
)

from .undo import is_internal_table


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _JsonProbeCursor:
    """Answers the stock `sql LIKE '%json_valid("<column>")%'` probe from the table's SQL.

    That pattern exceeds D1's 50-byte LIKE limit for long column names, and the stock probe costs
    one round trip per column.
    """

    def __init__(self, cursor):
        self._cursor = cursor
        self._table_sql = None

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def execute(self, sql, params=None):
        if not params or len(params) != 2 or "sql LIKE" not in sql:
            return self._cursor.execute(sql, params)
        if self._table_sql is None:
            self._cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = %s",
                [params[0]],
            )
            self._table_sql = ((self._cursor.fetchone() or [""])[0] or "").lower()
        return _Rows(
            [(self._table_sql,)]
            if params[1].strip("%").lower() in self._table_sql
            else []
        )


class CFDatabaseIntrospection(SQLiteDatabaseIntrospection):
    def get_table_list(self, cursor):
        return [
            table
            for table in super().get_table_list(cursor)
            if not is_internal_table(table.name)
        ]

    def get_table_description(self, cursor, table_name):
        return super().get_table_description(_JsonProbeCursor(cursor), table_name)
