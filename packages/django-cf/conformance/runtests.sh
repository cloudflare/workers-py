#!/usr/bin/env bash
# Run Django's runtests.py with the conformance settings; see conformance/README.md.
# usage: DJANGO_SRC=/path/to/django [D1_SETTINGS=test_d1] [CONFORMANCE_PYTHON=/venv/bin/python] conformance/runtests.sh [runtests args...]
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
: "${DJANGO_SRC:?set DJANGO_SRC to a Django checkout}"
python="${CONFORMANCE_PYTHON:-$here/../.venv/bin/python}"
# A .pth rather than PYTHONPATH: tests that spawn manage.py replace PYTHONPATH wholesale.
# Prepended, as the shim must hide the installed workers-runtime-sdk.
printf 'import sys; sys.path[:0] = ["%s", "%s"]\n' "$here/shim" "$here/settings" > "$("$python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/django_cf_conformance.pth"
cd "$DJANGO_SRC/tests"
exec "$python" runtests.py --settings="${D1_SETTINGS:-test_d1}" --parallel=1 "$@"
