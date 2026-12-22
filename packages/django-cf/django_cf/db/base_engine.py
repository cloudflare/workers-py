import time
from contextlib import contextmanager

from django.core.exceptions import ImproperlyConfigured
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.sqlite3.base import DatabaseWrapper as SQLiteDatabaseWrapper
from django.db.backends.sqlite3.client import DatabaseClient as CFDatabaseClient
from django.db.backends.utils import debug_transaction

from . import dbapi
from .creation import CFDatabaseCreation
from .features import CFDatabaseFeatures
from .introspection import CFDatabaseIntrospection
from .operations import CFDatabaseOperations
from .schema import CFDatabaseSchemaEditor


class CFDatabaseWrapper(SQLiteDatabaseWrapper):
    """Django's SQLite backend over a Cloudflare binding; subclasses implement the driver.

    Driver contract (see dbapi.py): run_read(sql, binds), run_batch(statements).
    """

    # "sqlite" so Django applies its SQLite-specific SQL (as_sqlite) and vendor checks.
    vendor = "sqlite"
    Database = dbapi
    SchemaEditorClass = CFDatabaseSchemaEditor
    client_class = CFDatabaseClient
    creation_class = CFDatabaseCreation
    features_class = CFDatabaseFeatures
    introspection_class = CFDatabaseIntrospection
    ops_class = CFDatabaseOperations

    emulate_transactions = True
    # Django makes a wrapper per request here, so out-of-band schema changes are noticed.
    undo_ready = False
    lock_timeout = 5
    lock_lease = 30

    def get_database_version(self):
        return self.features.minimum_database_version

    def get_connection_params(self):
        options = self.settings_dict["OPTIONS"]
        self.lock_timeout = options.get("timeout", self.lock_timeout)
        self.lock_lease = options.get("transaction_lease", self.lock_lease)
        mode = options.get("transaction_mode")
        if mode is not None and mode.upper() not in self.transaction_modes:
            valid = ", ".join(repr(name) for name in sorted(self.transaction_modes))
            raise ImproperlyConfigured(
                f"settings.DATABASES[{self.alias!r}]['OPTIONS']['transaction_mode'] is improperly "
                f"configured to {mode!r}. Use one of {valid}, or None."
            )
        self.transaction_mode = mode.upper() if mode else None
        return {}

    def get_new_connection(self, conn_params):
        return dbapi.connect(self, self.emulate_transactions)

    def create_cursor(self, name=None):
        return self.connection.cursor()

    def close(self):
        self.validate_thread_sharing()
        BaseDatabaseWrapper.close(self)

    def is_in_memory_db(self):
        return False

    def is_usable(self):
        return True

    def _savepoint_allowed(self):
        return BaseDatabaseWrapper._savepoint_allowed(self)

    def _set_autocommit(self, autocommit):
        with self.wrap_database_errors:
            self.connection.set_autocommit(autocommit)

    def _start_transaction_under_autocommit(self):
        begin = f"BEGIN {self.transaction_mode}" if self.transaction_mode else "BEGIN"
        with debug_transaction(self, begin):
            self._set_autocommit(False)
            if self.transaction_mode in {"IMMEDIATE", "EXCLUSIVE"}:
                self.lock_for_writing()

    def lock_for_writing(self):
        self.ensure_connection()
        with self.wrap_database_errors:
            self.connection.lock()

    def _savepoint(self, sid):
        self.connection.savepoint(sid)

    def _savepoint_rollback(self, sid):
        with self.wrap_database_errors:
            self.connection.savepoint_rollback(sid)

    def _savepoint_commit(self, sid):
        with self.wrap_database_errors:
            self.connection.savepoint_release(sid)

    @contextmanager
    def deferred_batch(self, queue_writes=False):
        """Connection.deferred_batch() with errors raised as django.db exceptions."""
        self.ensure_connection()
        with self.wrap_database_errors, self.connection.deferred_batch(queue_writes):
            yield self.connection

    def install_undo_triggers(self):
        self.ensure_connection()
        with self.wrap_database_errors:
            self.connection.install_undo_triggers()

    def disable_constraint_checking(self):
        """Foreign keys stay on; writes that break one are held back, see held_writes.py."""
        self.ensure_connection()
        self.connection.hold_violations = self.emulate_transactions
        return True

    @property
    def holds_violations(self):
        return self.connection is not None and self.connection.hold_violations

    def enable_constraint_checking(self):
        self.connection.hold_violations = False
        with self.wrap_database_errors:
            self.connection.apply_held(strict=self.connection.autocommit)

    def check_constraints(self, table_names=None):
        self.ensure_connection()
        with self.wrap_database_errors:
            self.connection.apply_held(strict=True)
        super().check_constraints(table_names)

    def run_query(self, query, params=None):
        """Run raw SQL outside Django's cursor wrappers; returns the cursor."""
        self.ensure_connection()
        return self.connection.cursor().execute(query, params)

    def pause(self, seconds):
        time.sleep(seconds)

    def run_read(self, sql, binds):
        raise NotImplementedError

    def run_batch(self, statements):
        raise NotImplementedError
