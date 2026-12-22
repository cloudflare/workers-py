"""The undo-log transaction emulation, exercised against real SQLite through SQLiteDriver."""

import pytest

from django_cf.db import dbapi
from django_cf.db.undo import LOG_TABLE

from .sqlite_driver import SQLiteDriver


@pytest.fixture
def driver():
    return SQLiteDriver()


@pytest.fixture
def conn(driver):
    connection = dbapi.connect(driver)
    cursor = connection.cursor()
    cursor.execute(
        "CREATE TABLE author (id INTEGER PRIMARY KEY, name TEXT UNIQUE, blob BLOB, score REAL)"
    )
    cursor.execute(
        "CREATE TABLE book (id INTEGER PRIMARY KEY, author_id INTEGER REFERENCES author (id), title TEXT)"
    )
    cursor.execute("CREATE TABLE tag (slug TEXT PRIMARY KEY, label TEXT)")
    return connection


def rows(conn, sql):
    return conn.cursor().execute(sql).fetchall()


def test_autocommit_writes_are_not_logged(conn):
    cursor = conn.cursor().execute("INSERT INTO author (name) VALUES (%s)", ["a"])
    assert (cursor.rowcount, cursor.lastrowid) == (1, 1)
    assert (
        rows(conn, f"SELECT name FROM sqlite_master WHERE name = '{LOG_TABLE}'") == []
    )


def test_rollback_restores_inserts_updates_and_deletes(conn):
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO author (name, blob, score) VALUES (%s, %s, %s)",
        ["a", b"\x00\x01", 0.1 + 0.2],
    )
    cursor.execute("INSERT INTO author (id, name) VALUES (5, 'solo')")
    cursor.execute("INSERT INTO book (author_id, title) VALUES (1, 'kept')")
    cursor.execute("INSERT INTO tag VALUES ('t', 'it''s')")
    before = [
        rows(conn, f"SELECT * FROM {table} ORDER BY 1")
        for table in ("author", "book", "tag")
    ]

    conn.set_autocommit(False)
    cursor.execute("INSERT INTO author (name) VALUES ('b')")
    cursor.execute(
        "INSERT INTO book (author_id, title) SELECT id, 'gone' FROM author WHERE name = 'b'"
    )
    cursor.execute("UPDATE author SET name = 'z', blob = NULL, score = 2 WHERE id = 1")
    cursor.execute("UPDATE author SET id = 9 WHERE id = 5")
    cursor.execute("UPDATE tag SET slug = 'u', label = NULL")
    cursor.execute("DELETE FROM book")
    cursor.execute("DELETE FROM author")
    assert rows(conn, "SELECT count(*) FROM author") == [(0,)]
    conn.rollback()

    assert [
        rows(conn, f"SELECT * FROM {table} ORDER BY 1")
        for table in ("author", "book", "tag")
    ] == before
    assert rows(conn, f"SELECT count(*) FROM {LOG_TABLE}") == [(0,)]


def test_commit_keeps_changes_and_clears_the_log(conn):
    conn.set_autocommit(False)
    conn.cursor().execute("INSERT INTO author (name) VALUES ('a')")
    assert rows(conn, f"SELECT count(*) FROM {LOG_TABLE}") == [(1,)]
    conn.commit()
    conn.rollback()
    assert rows(conn, "SELECT name FROM author") == [("a",)]
    assert rows(conn, f"SELECT count(*) FROM {LOG_TABLE}") == [(0,)]


def test_savepoints_roll_back_to_their_mark(conn):
    cursor = conn.cursor()
    conn.set_autocommit(False)
    cursor.execute("INSERT INTO author (name) VALUES ('a')")
    conn.savepoint("s1")
    cursor.execute("INSERT INTO author (name) VALUES ('b')")
    conn.savepoint("s2")
    cursor.execute("INSERT INTO author (name) VALUES ('c')")
    conn.savepoint_rollback("s2")
    assert rows(conn, "SELECT name FROM author ORDER BY 1") == [("a",), ("b",)]
    cursor.execute("INSERT INTO author (name) VALUES ('d')")
    conn.savepoint_rollback("s1")
    assert rows(conn, "SELECT name FROM author") == [("a",)]
    conn.commit()
    assert rows(conn, "SELECT name FROM author") == [("a",)]


def test_unknown_savepoint_raises(conn):
    with pytest.raises(dbapi.OperationalError):
        conn.savepoint_rollback("nope")
    with pytest.raises(dbapi.OperationalError):
        conn.savepoint_release("nope")


def test_failed_statement_leaves_the_gate_closed(conn, driver):
    cursor = conn.cursor()
    conn.set_autocommit(False)
    cursor.execute("INSERT INTO author (name) VALUES ('a')")
    with pytest.raises(dbapi.IntegrityError):
        cursor.execute("INSERT INTO author (name) VALUES ('a')")
    assert driver.run_read("SELECT tx FROM _dcf_lock", [])[1] == [(None,)]
    conn.rollback()
    assert rows(conn, "SELECT count(*) FROM author") == [(0,)]


def test_closing_mid_transaction_rolls_back(conn):
    conn.set_autocommit(False)
    conn.cursor().execute("INSERT INTO author (name) VALUES ('a')")
    conn.close()
    assert rows(conn, "SELECT count(*) FROM author") == [(0,)]


def test_triggers_follow_schema_changes(conn):
    cursor = conn.cursor()
    conn.set_autocommit(False)
    cursor.execute("INSERT INTO author (name) VALUES ('a')")
    conn.commit()
    cursor.execute("ALTER TABLE author ADD COLUMN extra TEXT")
    cursor.execute("ALTER TABLE author DROP COLUMN score")
    cursor.execute("UPDATE author SET extra = 'x'")
    conn.commit()
    cursor.execute("UPDATE author SET extra = 'y', name = 'b'")
    conn.rollback()
    assert rows(conn, "SELECT name, extra FROM author") == [("a", "x")]


def test_large_rollback_is_chunked(conn, driver, monkeypatch):
    monkeypatch.setattr("django_cf.db.undo.ROLLBACK_CHUNK", 10)
    cursor = conn.cursor()
    conn.set_autocommit(False)
    for n in range(35):
        cursor.execute("INSERT INTO tag VALUES (%s, %s)", [f"s{n}", "l"])
    driver.batches.clear()
    conn.rollback()
    assert len(driver.batches) == 4
    assert rows(conn, "SELECT count(*) FROM tag") == [(0,)]


def test_deferred_batch_groups_ddl_and_flushes_before_reads(conn, driver):
    conn.cursor().execute("INSERT INTO author (name) VALUES ('a')")
    conn.cursor().execute("INSERT INTO book (author_id, title) VALUES (1, 't')")
    with pytest.raises(dbapi.IntegrityError):
        conn.cursor().execute("DROP TABLE author")
    driver.batches.clear()
    with conn.deferred_batch():
        conn.cursor().execute("DROP TABLE author")
        conn.cursor().execute("DROP TABLE book")
        assert driver.batches == []
        assert (
            rows(
                conn, "SELECT name FROM sqlite_master WHERE name IN ('author', 'book')"
            )
            == []
        )
    (batch,) = driver.batches
    assert batch[1:] == [
        "PRAGMA defer_foreign_keys = on",
        "DROP TABLE author",
        "DROP TABLE book",
    ]


def test_executemany_sums_rowcount(conn):
    cursor = conn.cursor()
    cursor.executemany("INSERT INTO tag VALUES (%s, %s)", [("a", "x"), ("b", "y")])
    assert cursor.rowcount == 2


def test_cursor_reports_columns_and_rejects_use_after_close(conn):
    cursor = conn.cursor().execute("SELECT 1 AS one, 'x' AS two")
    assert [column[0] for column in cursor.description] == ["one", "two"]
    assert cursor.fetchone() == (1, "x")
    assert cursor.fetchone() is None
    cursor.close()
    with pytest.raises(dbapi.ProgrammingError):
        cursor.execute("SELECT 1")
