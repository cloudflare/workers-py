# Django conformance score

Runs Django's own test suite against the D1 backend and reports one number: tests passed.

```bash
python3 conformance/run.py --django /path/to/django-checkout --name myrun -j 6
# ... one line per test label ...
# SCORE: <tests passed>
```

A subset: `python3 conformance/run.py transactions schema --django ...`.
Per-label logs and counts land in `conformance/results/<name>/`.

The ceiling is what stock SQLite scores through the same harness:

```bash
python3 conformance/run.py --django /path/to/django-checkout --settings test_sqlite_reference
```

## Reference numbers

Django 6.0, miniflare 5.20261216.0, 2026-12-22:

| Backend | Score | Failed or errored | Skipped |
| --- | --- | --- | --- |
| django-cf 0.2.17 | 9382 | 5837, and 4 labels did not finish | 1517 |
| this backend | 17154 | 23 | 1451 |
| stock SQLite (ceiling) | 17199 | 0 | 1429 |

Django 5.2.6, same setup:

| Backend | Score | Failed or errored | Skipped |
| --- | --- | --- | --- |
| this backend | 16637 | 20 | 1438 |
| stock SQLite (ceiling) | 16676 | 1 | 1418 |

To score another Django version, give it its own venv.

What still fails, by cause:

- Real gaps: raw-SQL `REGEXP`, dates in raw cursor results, and an insert with a generated key that
  breaks a foreign key while checks are disabled.
- Tests that assert stdlib-`sqlite3` internals, exact SQL text (year lookups, `RETURNING`), or that
  batches are no larger than the bound-parameter limit (ours are).

The extra skips come from feature flags the backend honestly turns off
(`can_defer_constraint_checks`, `supports_any_value`).
Do not raise the score by skipping tests.

## How it works

- `bridge/` — a Worker run by miniflare that exposes a real local D1 database over HTTP
  (`serve.mjs <port>`). Each test label gets its own bridge and so an empty database.
- `shim/` — stand-ins for `pyodide.ffi` and `workers` that forward binding calls to the bridge,
  with the conversions workers-runtime-sdk applies. The backend under test is unmodified.
- `settings/` — Django settings for the D1 run and the SQLite reference, plus the test runner that
  records counts.
- `runtests.sh` — Django's `runtests.py` with those settings. It writes
  `django_cf_conformance.pth` into the venv so that tests spawning subprocesses still find the shim.
- `run.py` — runs every label in parallel and adds up the passes.

Needs `npm install` in `conformance/` (miniflare), and a venv holding django-cf, the Django checkout
installed editable, and Django's `tests/requirements/py3.txt`:

```bash
uv venv /path/to/venv
uv pip install --python /path/to/venv/bin/python -e packages/django-cf -e /path/to/django-checkout \
  -r /path/to/django-checkout/tests/requirements/py3.txt
export CONFORMANCE_PYTHON=/path/to/venv/bin/python
```

The shim is not Pyodide. `tests/d1/test_transactions.py` checks the same paths inside a real
Python Worker under `wrangler dev`.
