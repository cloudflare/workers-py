"""Stock SQLite through the same scoring runner: the ceiling the D1 score is compared against."""

from auto_field import DEFAULT_AUTO_FIELD  # noqa: F401

DATABASES = {
    "default": {"ENGINE": "django.db.backends.sqlite3"},
    "other": {"ENGINE": "django.db.backends.sqlite3"},
}

SECRET_KEY = "django_tests_secret_key"

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

USE_TZ = False

TEST_RUNNER = "d1_scoring.ScoringRunner"
