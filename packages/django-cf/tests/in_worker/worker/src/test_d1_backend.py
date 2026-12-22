"""D1 backend tests executed inside workerd."""

# pyright: reportMissingImports=false

import asyncio
from contextlib import contextmanager

import pytest
from django.db import connections, models

D1_BACKEND = connections["d1"]
D1_PARENT_TABLE = "_django_cf_d1_cursor_parents"
D1_CHILD_TABLE = "_django_cf_d1_cursor_children"


class D1CursorParent(models.Model):
    name = models.CharField(max_length=64)

    class Meta:
        app_label = "django_cf_in_worker"
        db_table = D1_PARENT_TABLE
        managed = False


class D1CursorChild(models.Model):
    parent = models.ForeignKey(D1CursorParent, on_delete=models.CASCADE)
    value = models.CharField(max_length=64)

    class Meta:
        app_label = "django_cf_in_worker"
        db_table = D1_CHILD_TABLE
        managed = False


def _drop_cursor_tables():
    D1_BACKEND.run_query(f"DROP TABLE IF EXISTS {D1_CHILD_TABLE}")
    D1_BACKEND.run_query(f"DROP TABLE IF EXISTS {D1_PARENT_TABLE}")


@contextmanager
def _cursor_tables():
    _drop_cursor_tables()
    try:
        D1_BACKEND.run_query(
            f"CREATE TABLE {D1_PARENT_TABLE} (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)"
        )
        D1_BACKEND.run_query(
            f"CREATE TABLE {D1_CHILD_TABLE} ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "parent_id INTEGER NOT NULL REFERENCES "
            f"{D1_PARENT_TABLE}(id), "
            "value TEXT NOT NULL)"
        )
        yield
    finally:
        _drop_cursor_tables()


class TestD1DatabaseWrapperConfiguration:
    def test_vendor_name(self):
        from django_cf.db.backends.d1.base import DatabaseWrapper

        # Django picks its SQLite-specific SQL by vendor.
        assert DatabaseWrapper.vendor == "sqlite"

    def test_display_name(self):
        from django_cf.db.backends.d1.base import DatabaseWrapper

        assert DatabaseWrapper.display_name == "D1"


class TestD1GetConnectionParams:
    def test_missing_binding_raises_error(self):
        from django.core.exceptions import ImproperlyConfigured

        from django_cf.db.backends.d1.base import DatabaseWrapper

        wrapper = DatabaseWrapper(
            {"CLOUDFLARE_BINDING": None, "OPTIONS": {}}, "missing-binding"
        )

        with pytest.raises(ImproperlyConfigured) as exc_info:
            wrapper.get_connection_params()

        assert "CLOUDFLARE_BINDING" in str(exc_info.value)

    def test_valid_binding_returns_params(self):
        assert D1_BACKEND.get_connection_params() == {"binding": "DB"}


class TestD1ExceptionHandling:
    def test_run_query_lets_binding_errors_propagate(self):
        wrapper = D1_BACKEND

        with pytest.raises(Exception, match="no such table"):
            wrapper.run_query("SELECT * FROM _django_cf_d1_missing_table")


class TestD1RunQuery:
    def test_read_query_returns_rows(self):
        wrapper = D1_BACKEND
        table = "_django_cf_d1_read"
        wrapper.run_query(f"DROP TABLE IF EXISTS {table}")
        wrapper.run_query(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, value TEXT)")
        wrapper.run_query(f"INSERT INTO {table} VALUES (%s, %s)", [1, "hello"])
        wrapper.run_query(f"INSERT INTO {table} VALUES (%s, %s)", [2, "world"])

        result = wrapper.run_query(
            f"SELECT id, value FROM {table} WHERE id >= %s ORDER BY id", [1]
        )

        assert list(result) == [(1, "hello"), (2, "world")]
        wrapper.run_query(f"DROP TABLE {table}")

    def test_write_query_returns_meta(self):
        wrapper = D1_BACKEND
        table = "_django_cf_d1_write"
        wrapper.run_query(f"DROP TABLE IF EXISTS {table}")
        wrapper.run_query(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, value TEXT)")

        result = wrapper.run_query(
            f"INSERT INTO {table} (id, value) VALUES (%s, %s)", [1, "x"]
        )

        assert list(result) == []
        assert result.rowcount == 1
        assert result.lastrowid == 1
        wrapper.run_query(f"DROP TABLE {table}")

    @pytest.mark.asyncio
    async def test_concurrent_cursors_on_one_wrapper_keep_independent_results(self):
        wrapper = D1_BACKEND

        async def execute(value):
            cursor = wrapper.cursor()
            cursor.execute("SELECT %s", [value])
            return cursor

        alpha_cursor, beta_cursor = await asyncio.gather(
            execute("alpha"), execute("beta")
        )

        assert alpha_cursor.fetchone() == ("alpha",)
        assert beta_cursor.fetchone() == ("beta",)

    def test_iterator_chunk_size_one_survives_nested_foreign_key_queries(self):
        """Make sure nested child-parent queryset returns a proper result"""
        with _cursor_tables():
            first_parent = D1CursorParent.objects.using("d1").create(name="alpha")
            second_parent = D1CursorParent.objects.using("d1").create(name="beta")
            D1CursorChild.objects.using("d1").create(
                parent_id=first_parent.pk, value="one"
            )
            D1CursorChild.objects.using("d1").create(
                parent_id=second_parent.pk, value="two"
            )

            queryset = D1CursorChild.objects.using("d1").order_by("id")
            seen = [
                (child.value, child.parent.name)
                for child in queryset.iterator(chunk_size=1)
            ]

            assert sorted(seen) == [("one", "alpha"), ("two", "beta")]
