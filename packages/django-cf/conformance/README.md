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

It is run by hand, not in CI. A full D1 run takes about 15 minutes with `-j 6`.

## Setup

Needs Node, `npm install` in `conformance/` (miniflare), and a venv holding django-cf, the Django
checkout installed editable, and Django's `tests/requirements/py3.txt`:

```bash
uv venv -p 3.12 /path/to/venv
uv pip install --python /path/to/venv/bin/python -e packages/django-cf -e /path/to/django-checkout \
  -r /path/to/django-checkout/tests/requirements/py3.txt
export CONFORMANCE_PYTHON=/path/to/venv/bin/python
```

Use one venv per Django version, and the same Python version for scores you compare.

## Reference numbers

Python 3.12, miniflare 5.20261216.0, 2026-12-24:

| | Django 6.0 | Django 5.2.6 |
| --- | --- | --- |
| django-cf 0.2.18 | 9282 and 9842 (two runs) | 8864 (one run) |
| stock SQLite (ceiling) | 17199 | 16676 |

Four labels do not finish on 0.2.18 and count as zero: `admin_views`, `auth_tests`,
`field_defaults` and `queries`.

**The 0.2.18 score varies by several hundred between identical runs.** `flush` empties tables in
the order of a Python set. When that order breaks a foreign key, D1 rejects the delete, and every
later test in the label fails on the leftover rows. `PYTHONHASHSEED` fixes the order, so set it when
comparing two versions of the backend, and try several values.

For the same reason the score overstates how many separate problems there are: one failed flush can
fail a whole label. Do not raise the score by skipping tests.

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

The shim is not Pyodide, so a change that passes here still needs the Worker suites in `tests/`.
