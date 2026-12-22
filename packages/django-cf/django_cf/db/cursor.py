from .dbapi_errors import ProgrammingError


class Cursor:
    arraysize = 1

    def __init__(self, connection):
        self.connection = connection
        self.description = None
        self.rowcount = -1
        self.lastrowid = None
        self._rows = iter(())
        self.closed = False

    def execute(self, sql, params=None):
        if self.closed:
            raise ProgrammingError("Cannot operate on a closed cursor.")
        columns, rows, self.rowcount, lastrowid = self.connection.run(sql, params)
        if lastrowid is not None:
            self.lastrowid = lastrowid
        self.description = [
            (name, None, None, None, None, None, None) for name in columns
        ] or None
        self._rows = iter(rows)
        return self

    def executemany(self, sql, param_list):
        total = 0
        for params in param_list:
            self.execute(sql, params)
            total += max(self.rowcount, 0)
        self.rowcount = total
        self.description = None
        self._rows = iter(())
        return self

    def fetchone(self):
        return next(self._rows, None)

    def fetchmany(self, size=None):
        size = self.arraysize if size is None else size
        return [row for _, row in zip(range(size), self._rows, strict=False)]

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return self._rows

    def close(self):
        self.closed = True
        self._rows = iter(())
