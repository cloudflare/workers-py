"""Native SQL for database functions Django's SQLite backend registers as Python UDFs.

`compile_override()` is consulted by the compilers in compiler.py before Django's own dispatch.
`%` is doubled in bodies because the SQL is %-formatted later.
"""

from django.core.exceptions import FullResultSet
from django.db.models import StdDev, Variance
from django.db.models.functions import (
    MD5,
    SHA1,
    SHA224,
    SHA256,
    SHA384,
    SHA512,
    Ceil,
    Cot,
    LPad,
    Power,
    Random,
    Repeat,
    Reverse,
    RPad,
)
from django.db.models.lookups import IRegex, Lookup, Regex

from .like import long_pattern_override
from .python_functions import hashed, regex

_PADDING = "substr(replace(hex(zeroblob(n - length(t))), '00', f), 1, n - length(t))"
_REVERSE = (
    "(WITH RECURSIVE r(s, rest) AS (SELECT '', t UNION ALL "
    "SELECT substr(rest, 1, 1) || s, substr(rest, 2) FROM r WHERE rest <> '') "
    "SELECT s FROM r WHERE rest = '')"
)


def _renamed(function):
    # as_sqlite, not as_sql: it is what casts DecimalField results back to NUMERIC.
    return lambda node, compiler, connection: node.as_sqlite(
        compiler, connection, function=function
    )


def _templated(template):
    return lambda node, compiler, connection: node.as_sqlite(
        compiler, connection, template=template
    )


def _over_operands(names, body):
    """Compile each operand once, name it, and evaluate `body` over those names."""

    def handler(node, compiler, connection):
        operands, params = [], []
        for name, expression in zip(names, node.get_source_expressions(), strict=False):
            sql, expression_params = compiler.compile(expression)
            operands.append(f"{sql} AS {name}")
            params.extend(expression_params)
        return f"(SELECT {body} FROM (SELECT {', '.join(operands)}))", tuple(params)

    return handler


def _filter_clause(node, compiler):
    if node.filter is None:
        return "", ()
    try:
        sql, params = compiler.compile(node.filter)
    except FullResultSet:
        return "", ()
    # Before Django 6.0 the filter is the bare condition.
    return (
        sql if not sql or sql.startswith(" FILTER") else f" FILTER (WHERE {sql})"
    ), params


def _spread(sample, root):
    """Variance (or its square root) from sums, as there is no aggregate UDF to lean on."""

    def handler(node, compiler, connection):
        value_sql, value_params = compiler.compile(node.source_expressions[0])
        filter_sql, filter_params = _filter_clause(node, compiler)
        x = f"CAST({value_sql} AS REAL)"
        params = []

        def aggregate(function, argument):
            params.extend(tuple(value_params) * argument.count(x))
            params.extend(filter_params)
            return f"{function}({argument}){filter_sql}"

        if sample:
            numerator = f"{aggregate('SUM', f'{x} * {x}')} - {aggregate('SUM', x)} * {aggregate('SUM', x)}"
            sql = f"(({numerator} / {aggregate('COUNT', x)}) / ({aggregate('COUNT', x)} - 1))"
        else:
            sql = f"({aggregate('AVG', f'{x} * {x}')} - {aggregate('AVG', x)} * {aggregate('AVG', x)})"
        sql = f"MAX(0.0, {sql})"
        return (f"SQRT({sql})" if root else sql), tuple(params)

    return handler


def _by_sample(root):
    population, sample = _spread(False, root), _spread(True, root)
    return lambda node, compiler, connection: (
        sample if node.function.endswith("_SAMP") else population
    )(node, compiler, connection)


_HANDLERS = {
    Power: _renamed("pow"),
    Ceil: _renamed("ceil"),
    Cot: _templated("(1 / TAN(%(expressions)s))"),
    Random: _templated("(RANDOM() / 18446744073709551616.0 + 0.5)"),
    LPad: _over_operands(
        "tnf", f"CASE WHEN length(t) >= n THEN substr(t, 1, n) ELSE {_PADDING} || t END"
    ),
    RPad: _over_operands(
        "tnf", f"CASE WHEN length(t) >= n THEN substr(t, 1, n) ELSE t || {_PADDING} END"
    ),
    Repeat: _over_operands(
        "tn", "CASE WHEN n IS NOT NULL THEN replace(hex(zeroblob(n)), '00', t) END"
    ),
    Reverse: _over_operands("t", _REVERSE),
    StdDev: _by_sample(root=True),
    Variance: _by_sample(root=False),
    Regex: regex,
    IRegex: regex,
    **{
        function: hashed(function.__name__.lower())
        for function in (MD5, SHA1, SHA224, SHA256, SHA384, SHA512)
    },
}


def compile_override(node, compiler, connection):
    """Return (sql, params) if this backend replaces Django's SQL for `node`, else None."""
    override = (
        long_pattern_override(node, compiler, connection)
        if isinstance(node, Lookup)
        else None
    )
    if override is not None:
        return override
    for node_class in type(node).__mro__:
        handler = _HANDLERS.get(node_class)
        if handler is not None:
            if not isinstance(node, Lookup):
                connection.ops.check_expression_support(node)
            return handler(node, compiler, connection)
    return None
