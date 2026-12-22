"""Regex lookups and hash functions, evaluated in Python because D1 has neither.

Compiling the query first reads the operand's distinct values, computes the answers here, and
passes them to the real query as one JSON parameter. Limits are in docs/d1-backend.md.
"""

import hashlib
import json
import re

from django.db import NotSupportedError, OperationalError
from django.db.models import Subquery
from django.db.models.expressions import Col, OuterRef
from django.db.models.lookups import IRegex

MAX_DISTINCT_VALUES = 5000


def _unsupported(node, reason):
    return NotSupportedError(
        f"{type(node).__name__} is computed outside the database on D1, and {reason}."
    )


def _from_clause(node, operand, compiler):
    """FROM clause for the one table `operand` reads, or "" for a constant."""
    parts = list(operand.flatten()) if hasattr(operand, "flatten") else []
    aliases = {part.alias for part in parts if isinstance(part, Col)}
    query = compiler.query
    if (
        len(aliases) > 1
        or any(isinstance(part, (Subquery, OuterRef)) for part in parts)
        or getattr(operand, "contains_aggregate", False)
        or getattr(operand, "contains_over_clause", False)
        or not getattr(query, "alias_cols", True)
        or not aliases <= set(getattr(query, "alias_map", {}))
    ):
        raise _unsupported(
            node,
            "its operand must come from columns of a single table in the same query",
        )
    if not aliases:
        return ""
    alias = aliases.pop()
    quote = compiler.connection.ops.quote_name
    return f" FROM {quote(query.alias_map[alias].table_name)} {quote(alias)}"


def _distinct_rows(node, compiler, connection, columns, params, from_clause):
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT DISTINCT {columns}{from_clause} LIMIT {MAX_DISTINCT_VALUES + 1}",
            params,
        )
        rows = cursor.fetchall()
    if len(rows) > MAX_DISTINCT_VALUES:
        raise _unsupported(
            node, f"its operand has more than {MAX_DISTINCT_VALUES} distinct values"
        )
    return [row for row in rows if row[0] is not None]


def _pattern(lookup, compiler, connection):
    rhs_sql, rhs_params = lookup.process_rhs(compiler, connection)
    if lookup.rhs_is_direct_value():
        return rhs_params[0]
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {rhs_sql}", rhs_params)
            return cursor.fetchone()[0]
    except OperationalError as exc:
        # Standing alone, a pattern that refers to the row fails with "no such column".
        if "no such column" not in str(exc):
            raise
        raise _unsupported(
            lookup, "its pattern cannot depend on the row being matched"
        ) from exc


def regex(lookup, compiler, connection):
    from_clause = _from_clause(lookup, lookup.lhs, compiler)
    lhs_sql, lhs_params = lookup.process_lhs(compiler, connection)
    pattern = _pattern(lookup, compiler, connection)
    if pattern is None:
        return "NULL", ()
    matcher = re.compile(
        str(pattern), re.IGNORECASE if isinstance(lookup, IRegex) else 0
    )
    rows = _distinct_rows(
        lookup, compiler, connection, lhs_sql, lhs_params, from_clause
    )
    matches = [
        value
        for (value,) in rows
        if not isinstance(value, bytes) and matcher.search(str(value))
    ]
    return f"{lhs_sql} IN (SELECT value FROM json_each(%s))", (
        *lhs_params,
        json.dumps(matches),
    )


def hashed(algorithm):
    def handler(node, compiler, connection):
        (operand,) = node.get_source_expressions()
        from_clause = _from_clause(node, operand, compiler)
        sql, params = compiler.compile(operand)
        rows = _distinct_rows(
            node,
            compiler,
            connection,
            f"v, hex(v) FROM (SELECT {sql} AS v{from_clause})",
            params,
            "",
        )
        # Keyed by hex because json_each() leaves escapes in keys undecoded.
        digests = {
            key: hashlib.new(algorithm, str(value).encode()).hexdigest()
            for value, key in rows
        }
        return (
            f"(SELECT j.value FROM (SELECT {sql} AS v) s JOIN json_each(%s) j ON s.v IS NOT NULL AND j.key = hex(s.v))",
            (*params, json.dumps(digests)),
        )

    return handler
