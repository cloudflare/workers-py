from contextlib import ExitStack

from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.backends.sqlite3.schema import (
    DatabaseSchemaEditor as SQLiteDatabaseSchemaEditor,
)
from django.db.backends.utils import strip_quotes

STASH_PREFIX = "_dcf_stash_"


class _Remake:
    """Reorders Django's table rebuild for D1; the why is in docs/d1-backend.md#table-rebuilds."""

    def __init__(self, editor, table):
        quote = editor.quote_name
        self.table = table
        self.stash = quote(STASH_PREFIX + strip_quotes(table))
        self._copy_prefix = f"INSERT INTO {quote('new__' + strip_quotes(table))} ("
        self._copy_suffix = f" FROM {quote(table)}"
        self._copy_target = f"INSERT INTO {quote(table)} ("
        self.stash_sql = f"CREATE TABLE {self.stash} AS SELECT * FROM {quote(table)}"
        self.copy_sql = None

    def take_copy(self, sql):
        """Hold back Django's row copy, retargeted from the stash into the final table name."""
        if (
            self.copy_sql is not None
            or not isinstance(sql, str)
            or not sql.startswith(self._copy_prefix)
        ):
            return False
        if not sql.endswith(self._copy_suffix):
            raise RuntimeError(f"Unrecognised table rebuild statement: {sql}")
        columns_and_values = sql[len(self._copy_prefix) : -len(self._copy_suffix)]
        self.copy_sql = f"{self._copy_target}{columns_and_values} FROM {self.stash}"
        return True


class CFDatabaseSchemaEditor(SQLiteDatabaseSchemaEditor):
    """SQLite schema editor for bindings where foreign keys cannot be switched off.

    Table drops and rebuilds go through deferred batches instead; see Connection.deferred_batch.
    """

    # Not DEFERRABLE: a deferred violation only surfaces as an opaque commit failure on D1.
    sql_create_inline_fk = "REFERENCES %(to_table)s (%(to_column)s)"
    sql_create_column_inline_fk = sql_create_inline_fk
    _remake = None

    def __enter__(self):
        self._session = ExitStack()
        self._db = self._session.enter_context(self.connection.deferred_batch())
        return BaseDatabaseSchemaEditor.__enter__(self)

    def __exit__(self, exc_type, exc_value, traceback):
        with self._session:
            if exc_type is not None:
                self._db.discard_queue()
            BaseDatabaseSchemaEditor.__exit__(self, exc_type, exc_value, traceback)
        if exc_type is None and not self.collect_sql:
            self.connection.install_undo_triggers()

    def execute(self, sql, params=()):
        if self._remake is None or not self._remake.take_copy(sql):
            super().execute(sql, params)

    def alter_db_table(self, model, old_db_table, new_db_table):
        super().alter_db_table(model, old_db_table, new_db_table)
        remake = self._remake
        if (
            remake is not None
            and remake.copy_sql is not None
            and new_db_table == remake.table
        ):
            super().execute(remake.copy_sql)
            super().execute(f"DROP TABLE {remake.stash}")

    def _remake_table(self, model, *args, **kwargs):
        with self.connection.deferred_batch(queue_writes=True):
            self._remake = _Remake(self, model._meta.db_table)
            try:
                super().execute(self._remake.stash_sql)
                super()._remake_table(model, *args, **kwargs)
            finally:
                self._remake = None
