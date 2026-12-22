"""Writes that broke a foreign key while constraint checks were disabled; see docs/d1-backend.md.

They wait here until the rows they reference exist, or fail when the transaction commits.
"""

import re

_RETURNING = re.compile(r"\bRETURNING\b", re.IGNORECASE)


class _Held:
    def __init__(self, statement):
        self.statement = statement
        self.applied_at = None


class HeldWrites:
    def __init__(self):
        self._entries = []
        self._retry = False

    @staticmethod
    def can_hold(sql, exc):
        # A RETURNING result cannot be made up, so such a write has to fail now.
        return "FOREIGN KEY constraint failed" in str(exc) and not _RETURNING.search(
            sql
        )

    @staticmethod
    def is_violation(exc):
        # D1 reports a deferred violation at the end of a batch as "internal error".
        return "FOREIGN KEY constraint failed" in str(exc) or "internal error" in str(
            exc
        )

    def add(self, statement):
        self._entries.append(_Held(statement))
        self._retry = True

    def pending(self):
        return [entry for entry in self._entries if entry.applied_at is None]

    def worth_retrying(self):
        """Whether anything was written since the last failed attempt."""
        return self._retry and bool(self.pending())

    def wrote(self):
        self._retry = True

    def failed(self):
        self._retry = False

    def applied(self, stmt_no):
        for entry in self.pending():
            entry.applied_at = stmt_no

    def mark(self):
        return len(self._entries)

    def rollback(self, mark, stmt_no):
        """Forget entries newer than the savepoint; hold again those applied after it."""
        del self._entries[mark:]
        for entry in self._entries:
            if entry.applied_at is not None and entry.applied_at > stmt_no:
                entry.applied_at = None
        self._retry = True

    def clear(self):
        self._entries.clear()
