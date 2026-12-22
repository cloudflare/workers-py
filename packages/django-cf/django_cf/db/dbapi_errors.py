"""PEP 249 exception hierarchy for the Cloudflare bindings."""


class Error(Exception):
    pass


class InterfaceError(Error):
    pass


class DatabaseError(Error):
    pass


class DataError(DatabaseError):
    pass


class OperationalError(DatabaseError):
    pass


class IntegrityError(DatabaseError):
    pass


class InternalError(DatabaseError):
    pass


class ProgrammingError(DatabaseError):
    pass


class NotSupportedError(DatabaseError):
    pass


_PREFIXES = ("Error: ", "D1_ERROR: ", "D1_EXEC_ERROR: ")


def translate(exc):
    """Map an exception raised by a binding call onto the hierarchy above."""
    if isinstance(exc, Error):
        return exc
    message = str(getattr(exc, "message", None) or exc)
    for prefix in _PREFIXES:
        message = message.removeprefix(prefix)
    if "SQLITE_CONSTRAINT" in message or "constraint failed" in message:
        return IntegrityError(message)
    if "D1_TYPE_ERROR" in message:
        return ProgrammingError(message)
    return OperationalError(message)
