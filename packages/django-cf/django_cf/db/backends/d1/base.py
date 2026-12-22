import asyncio

from django.core.exceptions import ImproperlyConfigured

from ...base_engine import CFDatabaseWrapper
from ...dbapi_errors import translate
from ...sqlconv import from_binding, js_binds, to_py


class DatabaseWrapper(CFDatabaseWrapper):
    display_name = "D1"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            from pyodide import ffi
        except ImportError as exc:
            raise ImproperlyConfigured(
                "django_cf.db.backends.d1 only runs inside a Python Worker"
            ) from exc
        self.ffi = ffi

    def get_connection_params(self):
        binding = self.settings_dict.get("CLOUDFLARE_BINDING")
        if not binding:
            raise ImproperlyConfigured(
                "settings.DATABASES is improperly configured. Please supply the CLOUDFLARE_BINDING value."
            )
        return {**super().get_connection_params(), "binding": binding}

    def get_new_connection(self, conn_params):
        self.binding = conn_params["binding"]
        return super().get_new_connection(conn_params)

    def _database(self):
        from workers import env

        return getattr(env, self.binding)

    @staticmethod
    def _prepare(database, sql, binds):
        statement = database.prepare(sql)
        return statement.bind(*js_binds(binds)) if binds else statement

    def _await(self, promise):
        try:
            return self.ffi.run_sync(promise)
        except Exception as exc:
            raise translate(exc) from exc

    def pause(self, seconds):
        self._await(asyncio.sleep(seconds))

    @property
    def _jsnull(self):
        return getattr(self.ffi, "jsnull", None)

    def _argument(self, database, value):
        """A binding wrapped by workers-runtime-sdk converts arguments itself; a bare JsProxy cannot."""
        if not isinstance(database, self.ffi.JsProxy):
            return value
        from js import Object

        return self.ffi.to_js(value, dict_converter=Object.fromEntries)

    def run_read(self, sql, binds):
        database = self._database()
        options = self._argument(database, {"columnNames": True})
        table = to_py(self._await(self._prepare(database, sql, binds).raw(options)))
        return list(table[0]), from_binding(table[1:], self._jsnull)

    def run_batch(self, statements):
        database = self._database()
        prepared = self._argument(
            database, [self._prepare(database, sql, binds) for sql, binds in statements]
        )
        results = []
        for result in to_py(self._await(database.batch(prepared))):
            records = result["results"]
            columns = list(records[0]) if records else []
            results.append(
                (
                    columns,
                    from_binding((record.values() for record in records), self._jsnull),
                )
            )
        return results
