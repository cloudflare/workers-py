from django.db.backends.sqlite3.features import (
    DatabaseFeatures as SQLiteDatabaseFeatures,
)

from .sqlconv import MAX_BOUND_PARAMETERS


class CFDatabaseFeatures(SQLiteDatabaseFeatures):
    """Shared by every Cloudflare SQLite binding; transactions are emulated, see docs/d1-backend.md."""

    minimum_database_version = (3, 31)
    supports_transactions = True
    atomic_transactions = True
    uses_savepoints = True
    can_release_savepoints = True
    can_rollback_ddl = False
    # Foreign keys are enforced when each statement (or batch) ends and cannot be switched off.
    can_defer_constraint_checks = False
    # Through held_writes.py.
    supports_forward_references = True
    can_clone_databases = False
    test_db_allows_multiple_connections = False
    max_query_params = MAX_BOUND_PARAMETERS
    supports_any_value = False


class NonTransactionalFeatures(CFDatabaseFeatures):
    """For bindings without an atomic batch primitive: every statement commits on its own."""

    supports_transactions = False
    atomic_transactions = False
    uses_savepoints = False
    can_release_savepoints = False
    supports_forward_references = False
