import re

from django.conf import settings
from django.db import DatabaseError
from django.db.backends.sqlite3.operations import (
    DatabaseOperations as SQLiteDatabaseOperations,
)
from django.db.models import IntegerField

from . import datetime_sql
from .batching import bulk_batch_size
from .sqlconv import exact_integer, quote_literal

_INTERVAL = "CAST(%s AS INTEGER /* microseconds */)"
_INTERVAL_PREFIX, _INTERVAL_SUFFIX = _INTERVAL.split("%s")


class CFDatabaseOperations(SQLiteDatabaseOperations):
    """SQLite operations with every Python UDF replaced by native SQL (see datetime_sql.py)."""

    compiler_module = "django_cf.db.compiler"

    def last_executed_query(self, cursor, sql, params):
        if not params:
            return sql
        if isinstance(params, dict):
            quoted = {name: quote_literal(value) for name, value in params.items()}
        else:
            quoted = tuple(quote_literal(value) for value in params)
        try:
            return sql % quoted
        except (TypeError, ValueError, KeyError):
            return sql

    def execute_sql_flush(self, sql_list):
        """One deferred batch: atomic, and table order cannot trip foreign keys. Not undoable."""
        with (
            self.connection.deferred_batch(queue_writes=True),
            self.connection.cursor() as cursor,
        ):
            for sql in sql_list:
                cursor.execute(sql)

    def _references_graph(self, table_name):
        """Tables reachable from `table_name` through foreign keys pointing at it (no REGEXP on D1)."""
        with self.connection.cursor() as cursor:
            cursor.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
            definitions = cursor.fetchall()
        reached, pending = [table_name], [table_name]
        while pending:
            target = pending.pop()
            pattern = re.compile(
                rf"\s+references\s+[\"']?{re.escape(target)}[\"']?\s*\(",
                re.IGNORECASE,
            )
            for name, sql in definitions:
                if name not in reached and sql and pattern.search(sql):
                    reached.append(name)
                    pending.append(name)
        return reached

    def bulk_batch_size(self, fields, objs):
        return bulk_batch_size(super().bulk_batch_size(fields, objs), fields, objs)

    def returning_columns(self, fields):
        if not fields:
            return "", ()
        columns = []
        for field in fields:
            column = f"{self.quote_name(field.model._meta.db_table)}.{self.quote_name(field.column)}"
            columns.append(
                exact_integer(column) if isinstance(field, IntegerField) else column
            )
        return "RETURNING " + ", ".join(columns), ()

    # The hook's name before Django 6.0.
    return_insert_columns = returning_columns

    def _localize(self, sql, params, tzname):
        if tzname and settings.USE_TZ:
            return datetime_sql.localize(
                sql, params, tzname, self.connection.timezone_name
            )
        return sql, params

    def date_extract_sql(self, lookup_type, sql, params):
        return datetime_sql.extract(lookup_type, sql, params)

    def time_extract_sql(self, lookup_type, sql, params):
        return datetime_sql.extract(lookup_type, sql, params)

    def datetime_extract_sql(self, lookup_type, sql, params, tzname):
        return datetime_sql.extract(lookup_type, *self._localize(sql, params, tzname))

    def date_trunc_sql(self, lookup_type, sql, params, tzname=None):
        return datetime_sql.date_trunc(
            lookup_type, *self._localize(sql, params, tzname)
        )

    def time_trunc_sql(self, lookup_type, sql, params, tzname=None):
        return datetime_sql.time_trunc(
            lookup_type, *self._localize(sql, params, tzname)
        )

    def datetime_trunc_sql(self, lookup_type, sql, params, tzname):
        return datetime_sql.datetime_trunc(
            lookup_type, *self._localize(sql, params, tzname)
        )

    def datetime_cast_date_sql(self, sql, params, tzname):
        return datetime_sql.cast_date(*self._localize(sql, params, tzname))

    def datetime_cast_time_sql(self, sql, params, tzname):
        return datetime_sql.cast_time(*self._localize(sql, params, tzname))

    def subtract_temporals(self, internal_type, lhs, rhs):
        micros = (
            datetime_sql.TIME_MICROS
            if internal_type == "TimeField"
            else datetime_sql.DATETIME_MICROS
        )
        return datetime_sql.difference(lhs, rhs, micros)

    def format_for_duration_arithmetic(self, sql):
        # Tags the duration operand so combine_duration_expression() can tell the two apart.
        return _INTERVAL % sql

    def combine_duration_expression(self, connector, sub_expressions):
        if connector not in ["+", "-", "*", "/"]:
            raise DatabaseError(f"Invalid connector for timedelta: {connector}.")
        if len(sub_expressions) != 2:
            raise ValueError("Too many params for timedelta operations.")
        lhs, rhs = sub_expressions
        if connector in "*/":
            return f"({lhs} {connector} {rhs})"
        if lhs.startswith(_INTERVAL_PREFIX) and lhs.endswith(_INTERVAL_SUFFIX):
            return datetime_sql.shifted_by_micros(
                rhs, lhs, connector, moment_first=False
            )
        return datetime_sql.shifted_by_micros(lhs, rhs, connector, moment_first=True)

    def combine_expression(self, connector, sub_expressions):
        if connector == "^":
            return "pow({})".format(",".join(sub_expressions))
        if connector == "#":
            lhs, rhs = sub_expressions
            return f"(SELECT (l | r) - (l & r) FROM (SELECT {lhs} AS l, {rhs} AS r))"
        return super().combine_expression(connector, sub_expressions)
