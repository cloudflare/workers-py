"""These suites run on the host against sqlite3, so stub the SDK that `django_cf` imports."""

import sys
from types import SimpleNamespace

sys.modules.setdefault("workers", SimpleNamespace(wsgi=None))
