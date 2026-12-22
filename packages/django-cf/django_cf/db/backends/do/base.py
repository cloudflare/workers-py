from ...base_engine import CFDatabaseWrapper
from ...dbapi_errors import translate
from ...features import NonTransactionalFeatures
from ...sqlconv import from_binding, js_binds, to_py
from .storage import get_storage


class DatabaseWrapper(CFDatabaseWrapper):
    display_name = "DO"
    features_class = NonTransactionalFeatures
    emulate_transactions = False

    def run_read(self, sql, binds):
        try:
            from pyodide.ffi import jsnull
        except ImportError:
            jsnull = None
        try:
            cursor = get_storage().exec(sql, *js_binds(binds))
            return list(cursor.columnNames), from_binding(
                to_py(cursor.raw().toArray()), jsnull
            )
        except Exception as exc:
            raise translate(exc) from exc

    def run_batch(self, statements):
        return [self.run_read(sql, binds) for sql, binds in statements]
