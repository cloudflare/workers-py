import datetime
import decimal

import pytest

from django_cf.db import sqlconv
from django_cf.db.dbapi_errors import (
    IntegrityError,
    OperationalError,
    ProgrammingError,
    translate,
)


def test_no_params_means_no_formatting():
    assert sqlconv.convert("SELECT '%s' LIKE 'a%'", None) == (
        "SELECT '%s' LIKE 'a%'",
        [],
    )


def test_text_is_bound_and_percent_is_unescaped():
    assert sqlconv.convert("SELECT %s WHERE a LIKE 'x%%'", ["v"]) == (
        "SELECT ? WHERE a LIKE 'x%'",
        ["v"],
    )


def test_integers_booleans_and_null_are_inlined():
    sql, binds = sqlconv.convert("VALUES (%s, %s, %s, %s)", [7, True, None, 2**62])
    assert sql == f"VALUES (7, 1, NULL, {2**62})"
    assert binds == []


def test_negative_integer_cannot_form_a_comment():
    assert sqlconv.convert("SELECT 1-%s", [-5])[0] == "SELECT 1- -5"


def test_integer_outside_64_bits_is_rejected():
    with pytest.raises(OverflowError):
        sqlconv.convert("SELECT %s", [2**63])


def test_named_parameters():
    assert sqlconv.convert("SELECT %(a)s, %(b)s, %(a)s", {"a": "x", "b": 2}) == (
        "SELECT ?, 2, ?",
        ["x", "x"],
    )


@pytest.mark.parametrize("params", [["a"], ["a", "b", "c"]])
def test_parameter_count_mismatch(params):
    with pytest.raises(ProgrammingError):
        sqlconv.convert("SELECT %s, %s", params)


def test_values_are_adapted_to_sqlite_text():
    moment = datetime.datetime(2024, 5, 6, 7, 8, 9, 10)
    _, binds = sqlconv.convert(
        "SELECT %s, %s, %s", [decimal.Decimal("1.50"), moment, moment.date()]
    )
    assert binds == ["1.50", "2024-05-06 07:08:09.000010", "2024-05-06"]


def test_unsupported_type_is_rejected():
    with pytest.raises(ProgrammingError):
        sqlconv.convert("SELECT %s", [object()])


def test_text_is_inlined_only_past_the_variable_limit():
    values = [f"it's {n}" for n in range(sqlconv.MAX_BOUND_PARAMETERS + 1)]
    placeholders = ", ".join(["%s"] * len(values))
    sql, binds = sqlconv.convert(f"SELECT {placeholders}", values)
    assert binds == []
    assert "'it''s 0'" in sql
    _, binds = sqlconv.convert(f"SELECT {placeholders[4:]}", values[1:])
    assert len(binds) == sqlconv.MAX_BOUND_PARAMETERS


@pytest.mark.parametrize(
    "sql, kind",
    [
        ("SELECT 1", sqlconv.READ),
        ("  (SELECT 1) UNION (SELECT 2)", sqlconv.READ),
        ("-- note\nPRAGMA table_info(t)", sqlconv.READ),
        ("WITH c AS (SELECT 1) SELECT * FROM c", sqlconv.READ),
        ("WITH c AS (SELECT 1) DELETE FROM t", sqlconv.WRITE),
        ("insert into t values (1)", sqlconv.WRITE),
        ("UPDATE t SET a = 1", sqlconv.WRITE),
        ("CREATE TABLE t (a)", sqlconv.DDL),
        ("ALTER TABLE t ADD COLUMN b", sqlconv.DDL),
        ("DROP INDEX i", sqlconv.DDL),
    ],
)
def test_classify(sql, kind):
    assert sqlconv.classify(sql) == kind


@pytest.mark.parametrize(
    "sql, table",
    [
        ('ALTER TABLE "my ""t" DROP COLUMN a', 'my "t'),
        ("alter table plain RENAME TO other", "plain"),
        ("CREATE TABLE t (a)", None),
    ],
)
def test_altered_table(sql, table):
    assert sqlconv.altered_table(sql) == table


def test_from_binding_normalises_null_and_blobs():
    jsnull = object()
    assert sqlconv.from_binding([[1, jsnull, None, [0, 255], "x"]], jsnull) == [
        (1, None, None, b"\x00\xff", "x")
    ]


@pytest.mark.parametrize(
    "message, expected",
    [
        (
            "Error: D1_ERROR: UNIQUE constraint failed: t.a: SQLITE_CONSTRAINT",
            IntegrityError,
        ),
        ("D1_ERROR: FOREIGN KEY constraint failed: SQLITE_CONSTRAINT", IntegrityError),
        ("D1_ERROR: no such table: t: SQLITE_ERROR", OperationalError),
        ("D1_TYPE_ERROR: Type 'bigint' not supported for value '1'", ProgrammingError),
    ],
)
def test_translate(message, expected):
    error = translate(Exception(message))
    assert type(error) is expected
    assert not str(error).startswith(("Error", "D1_ERROR"))
