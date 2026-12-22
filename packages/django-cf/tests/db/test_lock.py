"""The writer lock and recovery of abandoned transactions, against real SQLite."""

import pytest

from django_cf.db import dbapi
from django_cf.db.undo import LOG_TABLE, UNRECOVERABLE

from .sqlite_driver import SQLiteDriver


@pytest.fixture
def driver():
    return SQLiteDriver()


@pytest.fixture
def conn(driver):
    connection = dbapi.connect(driver)
    connection.cursor().execute(
        "CREATE TABLE item (id INTEGER PRIMARY KEY, name TEXT UNIQUE)"
    )
    connection.cursor().execute("INSERT INTO item VALUES (1, 'start')")
    return connection


@pytest.fixture
def other(conn, driver):
    return dbapi.connect(driver)


def names(conn):
    return [
        name
        for (name,) in conn.cursor()
        .execute("SELECT name FROM item ORDER BY id")
        .fetchall()
    ]


def owner(driver):
    return driver.run_read("SELECT owner FROM _dcf_lock", [])[1][0][0]


def expire_lease(driver):
    driver.run_batch([("UPDATE _dcf_lock SET expires = 0", [])])


def begin_and_rename(conn, name):
    conn.set_autocommit(False)
    conn.cursor().execute("UPDATE item SET name = %s WHERE id = 1", [name])


@pytest.mark.parametrize("autocommit", [True, False])
def test_other_writers_are_refused_until_commit(conn, other, driver, autocommit):
    begin_and_rename(conn, "mine")
    other.set_autocommit(autocommit)
    with pytest.raises(dbapi.OperationalError, match="database is locked"):
        other.cursor().execute("INSERT INTO item VALUES (2, 'theirs')")
    assert names(other) == ["mine"]
    conn.commit()
    other.cursor().execute("INSERT INTO item VALUES (2, 'theirs')")
    assert names(conn) == ["mine", "theirs"]


def test_a_waiting_writer_proceeds_once_the_lock_is_free(conn, other, driver):
    begin_and_rename(conn, "mine")
    driver.on_pause = conn.rollback
    other.cursor().execute("UPDATE item SET name = name || '!' WHERE id = 1")
    assert names(conn) == ["start!"]


def test_a_transaction_that_only_reads_takes_no_lock(conn, other, driver):
    conn.set_autocommit(False)
    assert names(conn) == ["start"]
    other.cursor().execute("INSERT INTO item VALUES (2, 'theirs')")
    conn.commit()


def test_explicit_lock_is_taken_before_any_write(conn, other, driver):
    conn.lock()
    assert not conn.locked
    conn.set_autocommit(False)
    conn.lock()
    with pytest.raises(dbapi.OperationalError, match="database is locked"):
        other.cursor().execute("INSERT INTO item VALUES (2, 'theirs')")
    conn.rollback()
    assert owner(driver) is None


def test_failed_first_write_does_not_keep_the_lock(conn, driver):
    conn.set_autocommit(False)
    with pytest.raises(dbapi.IntegrityError):
        conn.cursor().execute("INSERT INTO item VALUES (1, 'dup')")
    assert owner(driver) is None
    conn.cursor().execute("INSERT INTO item VALUES (2, 'ok')")
    conn.rollback()
    assert names(conn) == ["start"]


@pytest.mark.parametrize("autocommit", [True, False])
def test_an_expired_transaction_is_rolled_back_by_the_next_writer(
    conn, other, driver, autocommit
):
    begin_and_rename(conn, "abandoned")
    conn.cursor().execute("INSERT INTO item VALUES (2, 'abandoned too')")
    expire_lease(driver)
    other.set_autocommit(autocommit)
    other.cursor().execute("INSERT INTO item VALUES (3, 'next')")
    assert names(other) == ["start", "next"]
    other.set_autocommit(True)
    assert owner(driver) is None
    assert driver.run_read(f"SELECT count(*) FROM {LOG_TABLE}", [])[1] == [(0,)]


def test_a_transaction_that_lost_its_lock_cannot_write_commit_or_undo(
    conn, other, driver
):
    begin_and_rename(conn, "late")
    expire_lease(driver)
    other.cursor().execute("INSERT INTO item VALUES (3, 'next')")
    with pytest.raises(dbapi.OperationalError, match="transaction rolled back"):
        conn.cursor().execute("INSERT INTO item VALUES (4, 'late')")
    with pytest.raises(dbapi.OperationalError, match="transaction rolled back"):
        conn.commit()
    conn.rollback()
    assert names(conn) == ["start", "next"]


def test_an_expired_lease_nobody_took_is_still_good(conn, driver):
    begin_and_rename(conn, "slow")
    expire_lease(driver)
    conn.commit()
    assert names(conn) == ["slow"]


def test_undo_rows_that_cannot_be_replayed_do_not_block_writers(conn, other, driver):
    begin_and_rename(conn, "abandoned")
    # What a tool that bypasses the backend could do.
    driver.run_batch([("INSERT INTO item VALUES (9, 'start')", [])])
    expire_lease(driver)
    other.cursor().execute("INSERT INTO item VALUES (3, 'next')")
    assert names(other) == ["abandoned", "next", "start"]
    assert driver.run_read(f"SELECT DISTINCT tx FROM {LOG_TABLE}", [])[1] == [
        (UNRECOVERABLE,)
    ]
    other.cursor().execute("INSERT INTO item VALUES (4, 'again')")
