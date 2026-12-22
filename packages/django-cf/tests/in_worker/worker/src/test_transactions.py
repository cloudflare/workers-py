"""
D1 emulates transactions; Durable Objects do not support them.

These tests verify that each backend behaves as documented.
"""

# pyright: reportMissingImports=false

import contextlib
from unittest.mock import patch

import pytest
from django.db import IntegrityError, connections, transaction
from django.db.transaction import TransactionManagementError

ALIASES = ("d1", "do")
TRANSACTION_CONTROL_SQL = ("BEGIN", "SAVEPOINT", "RELEASE")
TABLE = "_django_cf_transactions"


def _get_connection(alias):
    connection = connections[alias]
    connection.ensure_connection()
    return connection


def _restore_connection_state(connection):
    connection.close()
    connection.run_on_commit = []
    connection.run_commit_hooks_on_set_autocommit_on = False
    connection.rollback_exc = None
    connection.needs_rollback = False
    connection.closed_in_transaction = False
    connection.in_atomic_block = False
    connection.atomic_blocks = []
    connection.savepoint_ids = []
    connection.commit_on_exit = True


def _select_one(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        return cursor.fetchone()


@contextlib.contextmanager
def _capture_sql(connection, alias, captured_sql):
    """Record what reaches the binding. The Durable Object has no storage in this Worker."""
    run_read, run_batch = connection.run_read, connection.run_batch

    def capture_read(sql, binds):
        captured_sql.append(sql)
        return (["1"], [(1,)]) if alias == "do" else run_read(sql, binds)

    def capture_batch(statements):
        captured_sql.extend(sql for sql, _ in statements)
        assert alias == "d1", f"unexpected write for do alias: {statements}"
        return run_batch(statements)

    with (
        patch.object(connection, "run_read", capture_read),
        patch.object(connection, "run_batch", capture_batch),
    ):
        yield


@pytest.fixture
def d1():
    connection = _get_connection("d1")
    connection.run_query(f"DROP TABLE IF EXISTS {TABLE}")
    connection.run_query(f"CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, value TEXT)")
    yield connection
    _restore_connection_state(connection)
    connection.run_query(f"DROP TABLE {TABLE}")


def _insert(connection, pk, value):
    with connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {TABLE} VALUES (%s, %s)", [pk, value])


def _rows(connection):
    return dict(connection.run_query(f"SELECT id, value FROM {TABLE}").fetchall())


def test_ensure_connection_starts_in_autocommit():
    for alias in ALIASES:
        connection = _get_connection(alias)
        try:
            assert connection.get_autocommit() is True
            assert connection.autocommit is True
        finally:
            _restore_connection_state(connection)


def test_on_commit_outside_atomic_executes_immediately():
    for alias in ALIASES:
        connection = _get_connection(alias)
        fired = []
        try:
            transaction.on_commit(
                lambda alias=alias, fired=fired: fired.append(alias), using=alias
            )

            assert fired == [alias]
            assert connection.run_on_commit == []
        finally:
            _restore_connection_state(connection)


def test_on_commit_inside_successful_atomic_defers_until_exit():
    for alias in ALIASES:
        connection = _get_connection(alias)
        fired = []
        try:
            with transaction.atomic(using=alias):
                transaction.on_commit(
                    lambda alias=alias, fired=fired: fired.append(alias),
                    using=alias,
                )

                assert fired == []
                assert len(connection.run_on_commit) == 1

            assert fired == [alias]
            assert connection.run_on_commit == []
            assert connection.get_autocommit() is True
        finally:
            _restore_connection_state(connection)


def test_failed_outer_atomic_discards_on_commit_and_recovers():
    for alias in ALIASES:
        connection = _get_connection(alias)
        fired = []
        try:
            with _capture_sql(connection, alias, []):
                with pytest.raises(RuntimeError, match="boom"):
                    with transaction.atomic(using=alias):
                        transaction.on_commit(
                            lambda alias=alias, fired=fired: fired.append(alias),
                            using=alias,
                        )
                        raise RuntimeError("boom")

                assert fired == []
                assert connection.run_on_commit == []
                assert connection.needs_rollback is False
                assert connection.get_autocommit() is True
                assert _select_one(connection) == (1,)
        finally:
            _restore_connection_state(connection)


def test_nested_atomic_emits_no_transaction_control_sql():
    for alias in ALIASES:
        connection = _get_connection(alias)
        captured_sql = []
        try:
            with _capture_sql(connection, alias, captured_sql):
                with transaction.atomic(using=alias):
                    with transaction.atomic(using=alias):
                        assert _select_one(connection) == (1,)

            assert any("SELECT 1" in query.upper() for query in captured_sql)
            assert not any(
                query.upper().startswith(TRANSACTION_CONTROL_SQL)
                for query in captured_sql
            )
        finally:
            _restore_connection_state(connection)


def test_do_caught_inner_exception_blocks_queries_until_outer_exit():
    connection = _get_connection("do")
    try:
        with _capture_sql(connection, "do", []):
            with pytest.raises(TransactionManagementError):
                with transaction.atomic(using="do"):
                    try:
                        with transaction.atomic(using="do"):
                            raise RuntimeError("boom")
                    except RuntimeError:
                        assert connection.needs_rollback is True
                        _select_one(connection)

            assert connection.needs_rollback is False
            assert connection.get_autocommit() is True
            assert _select_one(connection) == (1,)
    finally:
        _restore_connection_state(connection)


def test_d1_commits(d1):
    with transaction.atomic(using="d1"):
        _insert(d1, 1, "kept")

    assert _rows(d1) == {1: "kept"}


def test_d1_rolls_back_inserts_updates_and_deletes(d1):
    _insert(d1, 1, "one")
    _insert(d1, 2, "two")

    with pytest.raises(RuntimeError, match="boom"):
        with transaction.atomic(using="d1"):
            _insert(d1, 3, "three")
            with d1.cursor() as cursor:
                cursor.execute(f"UPDATE {TABLE} SET value = 'changed' WHERE id = 1")
                cursor.execute(f"DELETE FROM {TABLE} WHERE id = 2")
            assert _rows(d1) == {1: "changed", 3: "three"}
            raise RuntimeError("boom")

    assert _rows(d1) == {1: "one", 2: "two"}


def test_d1_rolls_back_to_a_savepoint(d1):
    with transaction.atomic(using="d1"):
        _insert(d1, 1, "outer")
        with pytest.raises(IntegrityError):
            with transaction.atomic(using="d1"):
                _insert(d1, 2, "inner")
                _insert(d1, 1, "duplicate")
        assert d1.needs_rollback is False
        _insert(d1, 3, "after")

    assert _rows(d1) == {1: "outer", 3: "after"}
