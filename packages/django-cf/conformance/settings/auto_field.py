"""The DEFAULT_AUTO_FIELD each Django version's own tests/test_sqlite.py runs with."""

import django

DEFAULT_AUTO_FIELD = (
    f"django.db.models.{'AutoField' if django.VERSION < (6, 0) else 'BigAutoField'}"
)
