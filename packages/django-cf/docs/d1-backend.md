# D1 database backend

How `django_cf.db` makes Django's ORM work on a D1 binding, and where it cannot.
The conformance score that tracks this is described in `conformance/README.md`.

## What D1 gives us

D1 is SQLite behind an API with no session. Each call is its own implicit transaction, and
`db.batch([...])` runs several statements in one atomic transaction. Beyond that:

| D1 behaviour | Consequence |
| --- | --- |
| `BEGIN`, `SAVEPOINT`, temp tables rejected | Transactions are emulated, see below |
| `PRAGMA foreign_keys = OFF` has no effect | Foreign keys are always enforced |
| `PRAGMA defer_foreign_keys = ON` works inside a batch | Used for held writes, flush, table drops and rebuilds |
| A violated deferred key fails the batch with an opaque "internal error" | Foreign keys are created non-deferrable |
| Numbers bind and return as JavaScript numbers | Integers are inlined into the SQL text; a result beyond ±(2^53 − 1) is read again as text |
| At most 100 bound parameters | Above that, text values are inlined as quoted literals |
| No user-defined functions | Maths, padding and date functions compile to built-ins; regexes and hashes run in the Worker |
| `LIKE` patterns over 50 bytes rejected | Long literal patterns are compiled to `INSTR`/`SUBSTR` comparisons |
| `changes` in result metadata counts trigger writes | Row counts come from `SELECT changes(), last_insert_rowid()` in the same batch |

## Layout

- `dbapi.py`, `cursor.py` — a PEP 249 connection and cursor over a driver exposing
  `run_read(sql, binds)` and `run_batch(statements)`. `backends/d1` and `backends/do` are the drivers.
- `sqlconv.py` — Django's `%s` SQL and parameters to SQLite text plus binds, and back.
- `lock.py`, `undo.py` — the writer lock and the undo log.
- `held_writes.py` — writes waiting for the rows they reference.
- `schema.py` — the schema editor.
- `operations.py`, `batching.py`, `datetime_sql.py`, `functions.py`, `python_functions.py`,
  `like.py`, `compiler.py` — SQL generation, including what Django's SQLite backend delegates to
  Python functions registered on the connection.

## Transactions

`atomic()` works, with rollback, nested savepoints and `on_commit`.

Writes run immediately. Triggers on each user table append the inverse statement of every row
change to `_dcf_undo`, tagged with the transaction id and the statement number. They act only while
`_dcf_lock.tx` is set, which each transactional write does for its own batch.

- **Commit** deletes the transaction's undo rows and releases the lock.
- **Savepoint** is a remembered statement number, held in the Worker.
- **Rollback** (to a savepoint or of the whole transaction) reads the undo SQL newer than the mark
  and replays it newest first, in atomic batches with foreign keys deferred.

Triggers are installed on the first write inside a transaction and reinstalled after schema
changes. Tables named `_dcf_*`, `_cf_*` and `sqlite_*` are skipped and hidden from introspection.

### Isolation

One transaction writes at a time. The first write in a transaction takes a database-wide lock, the
row in `_dcf_lock`, and commit or rollback releases it. Every write batch, transactional or not,
starts with a guard statement that fails the batch if someone else holds the lock, so checking it
costs no extra round trip. A refused writer retries, then raises `OperationalError: database is
locked`.

- **Writes never interleave**, so a rollback cannot overwrite another request's changes.
- **Reads do not wait and can see uncommitted writes** (read uncommitted).
- **Read-modify-write needs the lock before the read.** Use `select_for_update()`, which takes the
  whole-database lock, an `F()` expression, or `transaction_mode: "IMMEDIATE"`.
- **An abandoned transaction is rolled back.** The lock is a lease, renewed by each write. When it
  has expired, the next writer takes it over and replays the dead transaction's undo rows first. If
  the original Worker was only slow, its next write or commit raises `OperationalError`.
- If those undo rows cannot be replayed, which takes a write that bypassed the backend, the failure
  is logged and they stay in `_dcf_undo` as `unrecoverable`.

```python
DATABASES = {"default": {
    "ENGINE": "django_cf.db.backends.d1",
    "CLOUDFLARE_BINDING": "DB",
    "OPTIONS": {
        "timeout": 5,                # seconds a write waits for the lock
        "transaction_lease": 30,     # seconds between writes before a transaction counts as dead
        "transaction_mode": None,    # "IMMEDIATE" locks when atomic() starts, reads included
    },
}}
```

Keep `atomic()` blocks that write short: while one is open, every other write waits. With
`ATOMIC_REQUESTS`, that is from a view's first write until its response.

Checked on deployed D1 on 2026-12-22, with each transaction pausing 0.2–0.4 s: 10 overlapping
increments all succeeded; of 25, 7 to 13 gave up with `database is locked` and the counter matched the
successes exactly. A Worker killed for exceeding its CPU limit mid-transaction was rolled back by the
first writer after the lease.

### Limits of the emulation

- Until the next write, an abandoned transaction's changes stay visible to readers.
- Only writes through this backend respect the lock. `wrangler d1 execute` and other Workers on the
  same database do not.
- Tables created or altered outside Django are covered from the next request on.
- Run migrations while nothing else writes: a table has no undo triggers between its change and the
  end of the migration operation.
- Row writes beyond the row itself, per write inside `atomic()`: three to the lock row, and an undo
  row with its index entry added and later deleted. Autocommit writes only read the lock row.
- DDL is not undone (`can_rollback_ddl = False`).
- Rows deleted implicitly by `INSERT OR REPLACE` are not logged.
- `WITHOUT ROWID` and virtual tables are not covered.
- The undo statement for a row is a SQL literal, so a row with a very large blob can exceed D1's
  statement size limit.

The Durable Objects backend does not use any of this and stays non-transactional.

## Constraints and schema changes

Foreign keys cannot be switched off. Inside `constraint_checks_disabled()`, a write that breaks one
is held back in the Worker and retried, in one deferred batch, before the next read and when checks
are enabled again. So fixtures may contain forward and circular references. A reference still
missing at commit, or when checks are enabled outside a transaction, raises `IntegrityError`.

Until it is applied a held row is not in the database. A write that needs a value back, such as a
generated key, cannot be held and fails at once.

`Connection.deferred_batch()` groups statements into one atomic batch with foreign keys deferred.
The schema editor uses it to drop tables together with their dependants; `flush` uses it to empty
tables in any order.

### Table rebuilds

Django alters SQLite tables by creating `new__x`, copying, dropping `x` and renaming. On D1 the drop
fails when other rows reference `x`, even deferred. The schema editor reorders it, in one deferred
batch:

1. `CREATE TABLE _dcf_stash_x AS SELECT * FROM x`
2. create `new__x`, drop `x`, rename `new__x` to `x`
3. copy from the stash into `x` using Django's own column mapping, drop the stash

## Dates and time zones

Extract, truncate, cast and date arithmetic compile to `strftime`/`julianday` expressions.
Conversion to a named zone joins a `VALUES` table of that zone's UTC-offset transitions (1970–2070)
computed in Python from `zoneinfo`; being a subquery, it cannot appear in an index or constraint.
A database `TIME_ZONE` other than UTC adds a second such conversion, back to UTC first.

## Regexes and hashes

`__regex`, `__iregex`, `MD5` and `SHA1`…`SHA512` are computed in the Worker. Compiling the query
first reads the operand's distinct values, then passes the answers to the real query. This means:

- an extra query and a full scan of the operand's table, ignoring the query's other filters;
- `NotSupportedError` above 5000 distinct values, when the operand spans tables, or when a regex
  pattern depends on the row;
- no use in indexes or constraints, and rows written between the two queries are missed.

## Not supported

- `ANY_VALUE`.
- `REGEXP` and Django's other SQLite helper functions in raw SQL.
- Automatic conversion of dates in raw cursor results: D1 does not report column types.
