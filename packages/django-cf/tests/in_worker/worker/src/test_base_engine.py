"""Connection, cursor and feature tests of the shared engine, executed inside workerd."""

# pyright: reportMissingImports=false

from datetime import UTC
from decimal import Decimal

import pytest
from django.db import connections, models
from django.db.models.functions import TruncDay, TruncMonth, TruncYear

D1 = connections["d1"]
DO = connections["do"]
TABLE = "_django_cf_engine"


class EngineRecord(models.Model):
    name = models.CharField(max_length=64)
    created_at = models.DateTimeField(null=True)

    class Meta:
        app_label = "django_cf_in_worker"
        db_table = TABLE
        managed = False


@pytest.fixture
def table():
    D1.run_query(f"DROP TABLE IF EXISTS {TABLE}")
    D1.run_query(
        f"CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, name TEXT, created_at TEXT)"
    )
    for row in ((1, "a", None), (2, "b", None), (3, "c", None)):
        D1.run_query(f"INSERT INTO {TABLE} VALUES (%s, %s, %s)", row)
    yield TABLE
    D1.run_query(f"DROP TABLE {TABLE}")


def _select(table):
    return D1.run_query(f"SELECT id, name FROM {table} ORDER BY id")


class TestCursor:
    def test_iter(self, table):
        assert list(_select(table)) == [(1, "a"), (2, "b"), (3, "c")]

    def test_fetchone_then_fetchall_returns_remaining_rows(self, table):
        cursor = _select(table)

        assert cursor.fetchone() == (1, "a")
        assert cursor.fetchall() == [(2, "b"), (3, "c")]
        assert cursor.fetchone() is None
        assert cursor.fetchall() == []

    def test_fetchmany(self, table):
        cursor = _select(table)

        assert cursor.fetchmany() == [(1, "a")]
        assert cursor.fetchmany(0) == []
        assert cursor.fetchmany(5) == [(2, "b"), (3, "c")]
        assert cursor.fetchmany(5) == []

    def test_empty_result(self, table):
        cursor = D1.run_query(f"SELECT id FROM {table} WHERE id = 99")

        assert cursor.fetchone() is None
        assert cursor.fetchall() == []

    def test_description_names_columns(self, table):
        assert [column[0] for column in _select(table).description] == ["id", "name"]

    def test_duplicate_column_names_keep_every_value(self, table):
        cursor = D1.run_query(f"SELECT id, id + 1 AS id FROM {table} WHERE id = 1")

        assert cursor.fetchall() == [(1, 2)]

    def test_rowcount_counts_changed_rows(self, table):
        assert D1.run_query(f"UPDATE {table} SET name = 'x'").rowcount == 3
        assert D1.run_query(f"DELETE FROM {table} WHERE id > 1").rowcount == 2
        assert D1.run_query(f"DELETE FROM {table} WHERE id = 99").rowcount == 0

    def test_lastrowid(self, table):
        cursor = D1.run_query(f"INSERT INTO {table} (id, name) VALUES (42, 'x')")

        assert cursor.lastrowid == 42

    def test_cursors_keep_independent_results(self, table):
        first, second = _select(table), D1.run_query("SELECT 9")

        assert second.fetchone() == (9,)
        assert len(first.fetchall()) == 3


class TestParameters:
    def test_values_round_trip(self):
        values = [None, True, 2**40, 2**63 - 1, 1.5, "it's", b"\x00\xff"]
        row = D1.run_query("SELECT " + ", ".join(["%s"] * 7), values).fetchone()

        assert row == (None, 1, 2**40, 2**63 - 1, 1.5, "it's", b"\x00\xff")

    def test_decimal_is_sent_as_text(self):
        assert D1.run_query("SELECT %s", [Decimal("10.50")]).fetchone() == ("10.50",)

    def test_more_parameters_than_d1_binds(self, table):
        placeholders = ", ".join(["%s"] * 150)
        cursor = D1.run_query(
            f"SELECT id FROM {table} WHERE id IN ({placeholders})", range(2, 152)
        )

        assert sorted(cursor) == [(2,), (3,)]

    def test_percent_signs(self):
        assert D1.run_query("SELECT 'a%%b', %s", ["c%d"]).fetchone() == ("a%b", "c%d")
        assert D1.run_query("SELECT 'a%b'").fetchone() == ("a%b",)


class TestDateTruncation:
    def test_kinds(self, table):
        D1.run_query(f"DELETE FROM {table} WHERE id > 1")
        D1.run_query(f"UPDATE {table} SET created_at = '2023-05-17 10:20:30'")

        year, month, day = (
            EngineRecord.objects.using("d1")
            .values_list(
                TruncYear("created_at", tzinfo=UTC),
                TruncMonth("created_at", tzinfo=UTC),
                TruncDay("created_at", tzinfo=UTC),
            )
            .get()
        )

        assert year.isoformat() == "2023-01-01T00:00:00+00:00"
        assert month.isoformat() == "2023-05-01T00:00:00+00:00"
        assert day.isoformat() == "2023-05-17T00:00:00+00:00"


class TestFeatures:
    def test_d1_emulates_transactions(self):
        assert D1.features.supports_transactions is True
        assert D1.features.uses_savepoints is True

    def test_durable_objects_have_no_transactions(self):
        assert DO.features.supports_transactions is False
        assert DO.features.atomic_transactions is False
        assert DO.features.uses_savepoints is False
        assert DO.features.can_release_savepoints is False

    def test_constraint_checks_cannot_be_deferred(self):
        assert D1.features.can_defer_constraint_checks is False

    def test_max_query_params(self):
        assert D1.features.max_query_params == 100

    def test_bulk_insert_enabled(self):
        assert D1.features.has_bulk_insert is True
        assert D1.features.can_return_columns_from_insert is True


class TestLastExecutedQuery:
    def test_without_params(self):
        assert D1.ops.last_executed_query(None, "SELECT 1", None) == "SELECT 1"

    def test_with_params(self):
        query = D1.ops.last_executed_query(None, "SELECT %s, %s", [1, "it's"])

        assert query == "SELECT 1, 'it''s'"
