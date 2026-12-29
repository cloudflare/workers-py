from contextvars import ContextVar

# Durable Objects can share an isolate, so each request keeps the storage of its own object.
request_storage = ContextVar("request_storage", default=None)
storage = None


def set_storage(db):
    global storage  # noqa: PLW0603
    storage = db


def get_storage():
    db = request_storage.get()
    return storage if db is None else db
