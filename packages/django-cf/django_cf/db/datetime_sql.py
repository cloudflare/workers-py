"""Native SQLite SQL for the date/time helpers Django's SQLite backend implements as Python UDFs.

Bindings cannot register functions, so everything is built from strftime(). Bodies are written
against `{x}`; `bind()` substitutes the operand, via a one-row subquery when it carries
parameters or is long and is needed more than once. `%` is doubled because the SQL is %-formatted later.
"""

import datetime
import zoneinfo
from functools import lru_cache

from django.db import DataError, NotSupportedError

X = "dcf_x"
_LONG_OPERAND = 1000
_TRANSITIONS_FROM, _TRANSITIONS_UNTIL = (
    datetime.datetime(1970, 1, 1),
    datetime.datetime(2070, 1, 1),
)
_UTC = datetime.UTC
_INTEGER = "CAST(strftime('%%{code}', {{x}}) AS INTEGER)"
_EXTRACT = {
    "year": _INTEGER.format(code="Y"),
    "iso_year": _INTEGER.format(code="G"),
    "month": _INTEGER.format(code="m"),
    "day": _INTEGER.format(code="d"),
    "week": _INTEGER.format(code="V"),
    "week_day": f"({_INTEGER.format(code='w')} + 1)",
    "iso_week_day": _INTEGER.format(code="u"),
    "hour": _INTEGER.format(code="H"),
    "minute": _INTEGER.format(code="M"),
    "second": _INTEGER.format(code="S"),
    "quarter": f"(({_INTEGER.format(code='m')} + 2) / 3)",
}
_QUARTER_START = "date({x}, 'start of year', '+' || (((strftime('%%m', {x}) + 2) / 3 - 1) * 3) || ' months')"
_DATE_TRUNC = {
    "year": "date({x}, 'start of year')",
    "quarter": _QUARTER_START,
    "month": "date({x}, 'start of month')",
    "week": "date({x}, 'weekday 0', '-6 days')",
    "day": "date({x})",
}
_TIME_TRUNC = {
    "hour": "strftime('%%H:00:00', {x})",
    "minute": "strftime('%%H:%%M:00', {x})",
    "second": "strftime('%%H:%%M:%%S', {x})",
}
_DATETIME_TRUNC = {
    **{kind: f"({body} || ' 00:00:00')" for kind, body in _DATE_TRUNC.items()},
    "hour": "strftime('%%Y-%%m-%%d %%H:00:00', {x})",
    "minute": "strftime('%%Y-%%m-%%d %%H:%%M:00', {x})",
    "second": "strftime('%%Y-%%m-%%d %%H:%%M:%%S', {x})",
}
# Microseconds since the epoch; strftime() itself only keeps milliseconds.
_MICROS = "(CAST(strftime('%%s', {x}) AS INTEGER) * 1000000 + CAST(substr({x} || '.000000', {at}, 6) AS INTEGER))"
DATETIME_MICROS = _MICROS.replace("{at}", "21")
TIME_MICROS = _MICROS.replace("{at}", "10")


def bind(sql, params, body):
    uses = body.count("{x}")
    if uses == 1 or not (params or len(sql) > _LONG_OPERAND):
        return body.replace("{x}", sql), tuple(params) * uses
    return f"(SELECT {body.replace('{x}', X)} FROM (SELECT {sql} AS {X}))", tuple(
        params
    )


@lru_cache(maxsize=32)
def _utc_offsets(zone_name):
    """(offset before the first transition, [(UTC instant, offset seconds), ...]) for a zone."""
    zone = zoneinfo.ZoneInfo(zone_name)

    def offset_at(moment):
        return int(
            moment.replace(tzinfo=_UTC).astimezone(zone).utcoffset().total_seconds()
        )

    day, second = datetime.timedelta(days=1), datetime.timedelta(seconds=1)
    transitions, low = [], _TRANSITIONS_FROM
    initial = previous = offset_at(low)
    while low < _TRANSITIONS_UNTIL:
        high = low + day
        current = offset_at(high)
        if current != previous:
            start, end = low, high
            while end - start > second:
                middle = start + (end - start) // 2
                start, end = (
                    (middle, end) if offset_at(middle) == previous else (start, middle)
                )
            transitions.append((end.strftime("%Y-%m-%d %H:%M:%S"), current))
            previous = current
        low = high
    return initial, transitions


def _fixed_offset(text):
    hours, _, minutes = text.partition(":")
    return int(hours) * 3600 + int(minutes or 0) * 60


def _wall_clock_offsets(initial, transitions):
    """The offsets to undo, keyed by local time; ambiguous and skipped times resolve as fold=0."""
    reversed_transitions, previous = [], initial
    for start, offset in transitions:
        local = datetime.datetime.fromisoformat(start) + datetime.timedelta(
            seconds=max(previous, offset)
        )
        reversed_transitions.append((local.strftime("%Y-%m-%d %H:%M:%S"), -offset))
        previous = offset
    return -initial, reversed_transitions


def _shift_body(tzname, to_utc=False):
    """Body converting datetime `{x}` from UTC to `tzname`, or back, keeping microseconds."""
    extra = 0
    for sign in "+-":
        name, found, offset = tzname.partition(sign)
        if found and offset[:1].isdigit():
            tzname, extra = (
                name or "UTC",
                _fixed_offset(offset) * (1 if sign == "+" else -1),
            )
            break
    try:
        initial, transitions = _utc_offsets(tzname)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
        raise NotSupportedError(f"Unknown time zone {tzname!r}.") from exc
    if to_utc:
        initial, transitions = _wall_clock_offsets(initial, transitions)
        extra = -extra
    if not transitions:
        if initial + extra == 0:
            return "{x}"
        modifier = f"'{initial + extra:+d} seconds'"
    else:
        table = ", ".join(
            f"('{start}', {offset + extra})" for start, offset in transitions
        )
        modifier = (
            f"(COALESCE((SELECT column2 FROM (VALUES {table}) WHERE column1 <= {{x}} "
            f"ORDER BY column1 DESC LIMIT 1), {initial + extra}) || ' seconds')"
        )
    return (
        f"(strftime('%%Y-%%m-%%d %%H:%%M:%%S', {{x}}, {modifier}) || substr({{x}}, 20))"
    )


def localize(sql, params, tzname, conn_tzname):
    """Convert a stored datetime expression to `tzname`; a no-op when no conversion applies."""
    if not tzname or tzname == conn_tzname:
        return sql, tuple(params)
    if conn_tzname != "UTC":
        sql, params = bind(sql, params, _shift_body(conn_tzname, to_utc=True))
    return bind(sql, params, _shift_body(tzname))


def _lookup(table, kind, what, error=DataError):
    try:
        return table[kind.lower()]
    except KeyError:
        raise error(f"Invalid {what} lookup type: {kind!r}") from None


def extract(kind, sql, params):
    # ValueError, as Django's own backends raise for an unknown extract lookup.
    return bind(sql, params, _lookup(_EXTRACT, kind, "extract", ValueError))


def date_trunc(kind, sql, params):
    return bind(sql, params, _lookup(_DATE_TRUNC, kind, "date truncation"))


def time_trunc(kind, sql, params):
    return bind(sql, params, _lookup(_TIME_TRUNC, kind, "time truncation"))


def datetime_trunc(kind, sql, params):
    return bind(sql, params, _lookup(_DATETIME_TRUNC, kind, "datetime truncation"))


def cast_date(sql, params):
    return bind(sql, params, "date({x})")


def cast_time(sql, params):
    return bind(sql, params, "(time({x}) || substr({x}, 20, 7))")


def difference(lhs, rhs, micros):
    """Microseconds between two temporal expressions, each given as (sql, params)."""
    lhs_sql, lhs_params = bind(*lhs, micros)
    rhs_sql, rhs_params = bind(*rhs, micros)
    return f"({lhs_sql} - {rhs_sql})", (*lhs_params, *rhs_params)


def shifted_by_micros(moment_sql, micros_sql, sign, moment_first):
    """`moment ± microseconds` as text; the two operands stay in their original (parameter) order."""
    moment, micros = f"{moment_sql} AS m", f"{micros_sql} AS d"
    operands = f"{moment}, {micros}" if moment_first else f"{micros}, {moment}"
    total = DATETIME_MICROS.replace("{x}", "m") + f" {sign} d"
    return (
        "(SELECT CASE WHEN length(m) <= 10 THEN date(s, 'unixepoch') ELSE "
        "strftime('%%Y-%%m-%%d %%H:%%M:%%S', s, 'unixepoch') || "
        "CASE WHEN f THEN printf('.%%06d', f) ELSE '' END END "
        "FROM (SELECT m, (t - f) / 1000000 AS s, f FROM "
        "(SELECT m, t, ((t %% 1000000) + 1000000) %% 1000000 AS f FROM "
        f"(SELECT m, {total} AS t FROM (SELECT {operands})))))"
    )
