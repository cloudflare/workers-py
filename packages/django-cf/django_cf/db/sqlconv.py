"""Turn Django's format-style SQL into what a Cloudflare SQLite binding accepts; see docs/d1-backend.md."""

import datetime
import decimal
import math
import re

from .dbapi_errors import ProgrammingError

READ, WRITE, DDL = "read", "write", "ddl"

_PLACEHOLDER = re.compile(r"%(?:%|s|\((\w+)\)s)")
_LEADING_NOISE = re.compile(r"(?:\s+|\(|--[^\n]*\n?|/\*.*?\*/)*", re.DOTALL)
_FIRST_WORD = re.compile(r"[A-Za-z]+")
_DML_KEYWORD = re.compile(r"\b(?:INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)
_READ_WORDS = {"SELECT", "VALUES", "PRAGMA", "EXPLAIN"}
_WRITE_WORDS = {"INSERT", "UPDATE", "DELETE", "REPLACE"}
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1
MAX_BOUND_PARAMETERS = 100
MAX_SAFE_INTEGER = 2**53 - 1
_INTEGER_TAG = "_dcf_int:"


def classify(sql):
    match = _FIRST_WORD.match(sql, _LEADING_NOISE.match(sql).end())
    word = match.group().upper() if match else ""
    if word in _READ_WORDS:
        return READ
    if word in _WRITE_WORDS:
        return WRITE
    if word == "WITH":
        return WRITE if _DML_KEYWORD.search(sql) else READ
    return DDL


_ALTER_TABLE = re.compile(
    r'\s*ALTER\s+TABLE\s+(?:"((?:[^"]|"")+)"|([^\s"]+))', re.IGNORECASE
)


_DROP_TABLE = re.compile(r"\s*DROP\s+TABLE\b", re.IGNORECASE)


def is_drop_table(sql):
    return _DROP_TABLE.match(sql) is not None


def altered_table(sql):
    """Name of the table an ALTER TABLE statement targets, else None."""
    match = _ALTER_TABLE.match(sql)
    if not match:
        return None
    return match.group(1).replace('""', '"') if match.group(1) else match.group(2)


def js_binds(binds):
    """Binds as the Workers runtime takes them: bytes become a Uint8Array."""
    from pyodide.ffi import to_js

    return [to_js(value) if isinstance(value, bytes) else value for value in binds]


def adapt(value):
    """Convert a Python value into one the binding can bind."""
    if isinstance(value, (str, float)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, datetime.datetime):
        return value.isoformat(" ")
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    raise ProgrammingError(
        f"Error binding parameter: type '{type(value).__name__}' is not supported"
    )


def _render(value, binds, inline_text):
    if value is None:
        return "NULL"
    if isinstance(value, int):
        # Inlined: the bindings bind every JS number as REAL and reject BigInt.
        value = int(value)
        if not _INT64_MIN <= value <= _INT64_MAX:
            raise OverflowError("Python int too large to convert to SQLite INTEGER")
        return str(value) if value >= 0 else f" {value}"
    if inline_text and isinstance(
        value, (str, decimal.Decimal, datetime.date, datetime.time)
    ):
        text = adapt(value)
        if "\x00" not in text:
            return quote_literal(text)
    binds.append(adapt(value))
    return "?"


def convert(sql, params):
    """Return (sql, binds) with %s/%(name)s placeholders resolved; params=None means no formatting.

    Text is bound, unless that would exceed the binding's variable limit: then it is inlined too.
    """
    if params is None:
        return sql, []
    converted, binds = _convert(sql, params, inline_text=False)
    if len(binds) > MAX_BOUND_PARAMETERS:
        return _convert(sql, params, inline_text=True)
    return converted, binds


def _convert(sql, params, inline_text):
    binds = []
    named = isinstance(params, dict)
    positional = None if named else iter(params)
    consumed = 0

    def replace(match):
        nonlocal consumed
        token = match.group()
        if token == "%%":
            return "%"
        if match.group(1) is not None:
            if not named:
                raise ProgrammingError(
                    "named placeholder used with positional parameters"
                )
            return _render(params[match.group(1)], binds, inline_text)
        if named:
            raise ProgrammingError("positional placeholder used with named parameters")
        consumed += 1
        try:
            return _render(next(positional), binds, inline_text)
        except StopIteration:
            raise ProgrammingError(
                "not enough parameters for the SQL statement"
            ) from None

    converted = _PLACEHOLDER.sub(replace, sql)
    if not named and consumed != len(params):
        raise ProgrammingError("not all parameters were used in the SQL statement")
    return converted, binds


def from_binding(rows, jsnull=None):
    """Normalise rows returned by a binding: JS null -> None, byte arrays -> bytes."""
    return [
        tuple(
            None if v is None or v is jsnull else bytes(v) if isinstance(v, list) else v
            for v in row
        )
        for row in rows
    ]


def is_query(sql):
    """Whether a statement classified as a read can be wrapped in a CTE (PRAGMA cannot)."""
    word = _FIRST_WORD.match(sql, _LEADING_NOISE.match(sql).end())
    return word is not None and word.group().upper() in {"SELECT", "VALUES", "WITH"}


def inexact_columns(rows):
    """Indexes of columns holding numbers that a JavaScript number may have rounded."""
    return {
        index
        for row in rows
        for index, value in enumerate(row)
        if isinstance(value, (int, float)) and MAX_SAFE_INTEGER < abs(value) < math.inf
    }


def exact_integer(column):
    """SQL yielding an integer column, as tagged text when it would be rounded."""
    safe = f"BETWEEN {-MAX_SAFE_INTEGER} AND {MAX_SAFE_INTEGER}"
    return f"CASE WHEN {column} NOT {safe} THEN '{_INTEGER_TAG}' || {column} ELSE {column} END"


def with_integers_as_text(sql, width, columns):
    """Wrap a query so integers in `columns` arrive as text; restore_integers() undoes it."""
    names = ", ".join(f"c{i}" for i in range(width))
    selected = ", ".join(
        f"CASE typeof(c{i}) WHEN 'integer' THEN '{_INTEGER_TAG}' || c{i} ELSE c{i} END"
        if i in columns
        else f"c{i}"
        for i in range(width)
    )
    return f"WITH dcf_exact({names}) AS ({sql.rstrip().rstrip(';')}\n) SELECT {selected} FROM dcf_exact"


def restore_integers(rows, columns):
    def restore(index, value):
        if (
            index in columns
            and isinstance(value, str)
            and value.startswith(_INTEGER_TAG)
        ):
            return int(value.removeprefix(_INTEGER_TAG))
        return value

    return [
        tuple(restore(index, value) for index, value in enumerate(row)) for row in rows
    ]


def quote_literal(value):
    """SQL literal for a value, for display in last_executed_query()."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"X'{bytes(value).hex()}'"
    return "'{}'".format(str(value).replace("'", "''"))


def to_py(value):
    # An awaited result may arrive as a JsProxy or as a Python list that still holds proxies.
    if hasattr(value, "to_py"):
        return value.to_py()
    if isinstance(value, list):
        return [to_py(item) for item in value]
    return value
