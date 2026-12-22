"""Host-side stand-in for the Pyodide/Workers surface django-cf uses; see conformance/README.md.

Mirrors workers-runtime-sdk's wrapped bindings: arguments are plain Python and awaited results
come back as plain Python (None for SQL NULL, lists of ints for blobs).
"""

import asyncio
import base64
import http.client
import json
import os
import threading

MAX_SAFE_INTEGER = 2**53 - 1
_local = threading.local()


class JsException(Exception):
    def __init__(self, message, name="Error"):
        super().__init__(f"{name}: {message}")
        self.name = name
        self.message = message


class JsProxy:
    """Only a type to test against: wrapped bindings never hand one to the backend."""


class JsBuffer:
    def __init__(self, data):
        self.data = bytes(data)


def to_js(value, **_kwargs):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return JsBuffer(value)
    return value


def _encode_param(value):
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise JsException(
                f"D1_TYPE_ERROR: Type 'bigint' not supported for value '{value}'"
            )
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, JsBuffer):
        return {"$b64": base64.b64encode(value.data).decode()}
    raise JsException(
        f"D1_TYPE_ERROR: Type 'object' not supported for value '{value!r}'"
    )


def _post(payload):
    body = json.dumps(payload)
    for attempt in (0, 1):
        conn = getattr(_local, "conn", None)
        if conn is None:
            conn = _local.conn = http.client.HTTPConnection(
                "127.0.0.1", int(os.environ.get("D1_BRIDGE_PORT", "8799")), timeout=120
            )
        try:
            conn.request("POST", "/", body, {"Content-Type": "application/json"})
            reply = json.loads(conn.getresponse().read())
            break
        except (http.client.HTTPException, ConnectionError):
            conn.close()
            _local.conn = None
            if attempt:
                raise
    if not reply["ok"]:
        raise JsException(reply["error"])
    return reply["result"]


class Pending:
    def __init__(self, payload):
        self.payload = payload


def run_sync(pending):
    if asyncio.iscoroutine(pending):
        return asyncio.run(pending)
    return _post(pending.payload)


class D1PreparedStatement:
    def __init__(self, db, sql, params=()):
        self.db, self.sql, self.params = db, sql, list(params)

    def bind(self, *params):
        return D1PreparedStatement(
            self.db, self.sql, [_encode_param(p) for p in params]
        )

    def _payload(self):
        return {"sql": self.sql, "params": self.params}

    def raw(self, options=None):
        column_names = bool(options and options.get("columnNames"))
        return Pending(
            {"db": self.db, "op": "raw", "columnNames": column_names, **self._payload()}
        )

    def all(self):
        return Pending({"db": self.db, "op": "all", **self._payload()})

    run = all


class D1Database:
    def __init__(self, name):
        self.name = name

    def prepare(self, sql):
        return D1PreparedStatement(self.name, sql)

    def batch(self, statements):
        return Pending(
            {
                "db": self.name,
                "op": "batch",
                "stmts": [s._payload() for s in statements],
            }
        )


class Env:
    def __getattr__(self, name):
        return D1Database(name)
