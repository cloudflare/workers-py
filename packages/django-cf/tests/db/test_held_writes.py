"""Foreign key violations written while constraint checks are disabled, and exact integers."""

import pytest

from django_cf.db import dbapi

from .sqlite_driver import SQLiteDriver


class RoundingDriver(SQLiteDriver):
    """Returns numbers the way JavaScript does."""

    def run_read(self, sql, binds):
        columns, rows = super().run_read(sql, binds)
        return columns, [
            tuple(float(v) if isinstance(v, int) and abs(v) > 2**53 else v for v in row)
            for row in rows
        ]


@pytest.fixture
def conn():
    connection = dbapi.connect(SQLiteDriver())
    cursor = connection.cursor()
    cursor.execute(
        "CREATE TABLE node (id INTEGER PRIMARY KEY, parent INTEGER REFERENCES node (id))"
    )
    connection.set_autocommit(False)
    connection.hold_violations = True
    return connection


def ids(conn):
    return [
        i
        for (i,) in conn.cursor().execute("SELECT id FROM node ORDER BY id").fetchall()
    ]


def insert(conn, node, parent):
    return (
        conn.cursor()
        .execute("INSERT INTO node VALUES (%s, %s)", [node, parent])
        .rowcount
    )


def test_circular_references_are_written_once_complete(conn):
    assert insert(conn, 1, 2) == 1
    assert ids(conn) == []
    insert(conn, 2, 1)
    assert ids(conn) == [1, 2]
    conn.commit()
    assert ids(conn) == [1, 2]


def test_unresolved_reference_fails_the_commit(conn):
    insert(conn, 1, 99)
    conn.apply_held(strict=False)
    with pytest.raises(dbapi.IntegrityError, match="FOREIGN KEY"):
        conn.commit()
    conn.rollback()
    conn.commit()
    assert ids(conn) == []


def test_violations_are_not_held_unless_asked(conn):
    conn.hold_violations = False
    with pytest.raises(dbapi.IntegrityError):
        insert(conn, 1, 99)


def test_other_violations_are_never_held(conn):
    insert(conn, 1, None)
    with pytest.raises(dbapi.IntegrityError, match="UNIQUE"):
        insert(conn, 1, None)


def test_savepoint_rollback_forgets_newer_and_restores_older_held_writes(conn):
    insert(conn, 1, 2)
    conn.savepoint("s")
    insert(conn, 5, 6)
    insert(conn, 2, None)
    conn.savepoint_rollback("s")
    assert ids(conn) == []
    insert(conn, 2, None)
    assert ids(conn) == [1, 2]
    conn.savepoint_rollback("s")
    insert(conn, 2, 1)
    conn.commit()
    assert ids(conn) == [1, 2]


@pytest.mark.parametrize("value", [2**63 - 1, -(2**63), 2**53 + 1])
def test_large_integers_are_read_exactly(value):
    cursor = dbapi.connect(RoundingDriver()).cursor()
    cursor.execute(
        "SELECT %s AS id, 2 AS id, 1e300, 'x' UNION ALL SELECT 5, 6, 7, NULL ORDER BY 2;",
        [value],
    )
    assert [column[0] for column in cursor.description] == ["id", "id", "1e300", "'x'"]
    assert cursor.fetchall() == [(value, 2, 1e300, "x"), (5, 6, 7, None)]


def test_large_rowid_is_exact():
    cursor = dbapi.connect(RoundingDriver()).cursor()
    cursor.execute("CREATE TABLE big (id INTEGER PRIMARY KEY)")
    cursor.execute("INSERT INTO big VALUES (%s)", [2**62 + 1])
    assert cursor.lastrowid == 2**62 + 1
