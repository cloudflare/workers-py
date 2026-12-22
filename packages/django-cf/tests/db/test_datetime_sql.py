import datetime
import sqlite3
import zoneinfo

import pytest

from django_cf.db import datetime_sql

UTC = datetime.UTC
MOMENTS = [
    "2024-01-15 12:00:00.123456",
    "2024-07-15 23:30:00",
    # Either side of, and inside, the 2024 changes in New York, Paris and Sydney.
    "2024-03-10 01:59:59",
    "2024-03-10 02:30:00",
    "2024-03-10 03:00:00",
    "2024-11-03 00:59:59",
    "2024-11-03 01:30:00",
    "2024-11-03 02:00:00",
    "2024-03-31 02:30:00",
    "2024-10-27 02:30:00",
    "2024-10-06 02:30:00",
    "2024-04-07 02:30:00",
]
ZONES = ["UTC", "America/New_York", "Europe/Paris", "Australia/Sydney", "Asia/Kolkata"]


def evaluate(sql, params):
    return (
        sqlite3.connect(":memory:")
        .execute("SELECT " + (sql % tuple("?" * len(params))), params)
        .fetchone()[0]
    )


@pytest.mark.parametrize("conn_tz", ZONES)
@pytest.mark.parametrize("tz", ZONES)
def test_localize_matches_zoneinfo(conn_tz, tz):
    for text in MOMENTS:
        stored = datetime.datetime.fromisoformat(text).replace(
            tzinfo=zoneinfo.ZoneInfo(conn_tz)
        )
        # Via UTC: astimezone() between equal zones would skip normalising times inside a gap.
        expected = (
            stored.astimezone(UTC)
            .astimezone(zoneinfo.ZoneInfo(tz))
            .replace(tzinfo=None)
        )
        if tz == conn_tz:
            expected = stored.replace(tzinfo=None)
        actual = evaluate(*datetime_sql.localize("%s", [text], tz, conn_tz))
        assert datetime.datetime.fromisoformat(actual) == expected, text


def test_nested_conversion_stays_well_under_d1_statement_limit():
    sql, _ = datetime_sql.localize(
        '"app_event"."at"', [], "Europe/Paris", "America/New_York"
    )
    sql, _ = datetime_sql.datetime_trunc("quarter", sql, [])
    assert len(sql) < 50_000
