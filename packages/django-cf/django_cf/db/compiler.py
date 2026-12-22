from django.db.models.sql import compiler

from .functions import compile_override


class NativeFunctionsMixin:
    def compile(self, node):
        override = compile_override(node, self, self.connection)
        return override if override is not None else super().compile(node)


class SQLCompiler(NativeFunctionsMixin, compiler.SQLCompiler):
    def execute_sql(self, *args, **kwargs):
        if self.query.select_for_update:
            # Row locks do not exist here: the whole-database writer lock stands in for them.
            self.connection.lock_for_writing()
        return super().execute_sql(*args, **kwargs)


class SQLInsertCompiler(NativeFunctionsMixin, compiler.SQLInsertCompiler):
    def execute_sql(self, returning_fields=None):
        known = self._known_values(returning_fields) if returning_fields else None
        if known is None:
            return super().execute_sql(returning_fields)
        super().execute_sql(None)
        return known

    def _known_values(self, returning_fields):
        """What RETURNING would yield, if the objects already say; such an insert can be held back."""
        if not self.connection.holds_violations or not set(returning_fields) <= set(
            self.query.fields
        ):
            return None
        rows = [
            tuple(getattr(obj, field.attname) for field in returning_fields)
            for obj in self.query.objs
        ]
        if any(
            value is None or hasattr(value, "resolve_expression")
            for row in rows
            for value in row
        ):
            return None
        return rows


class SQLDeleteCompiler(NativeFunctionsMixin, compiler.SQLDeleteCompiler):
    pass


class SQLUpdateCompiler(NativeFunctionsMixin, compiler.SQLUpdateCompiler):
    pass


class SQLAggregateCompiler(NativeFunctionsMixin, compiler.SQLAggregateCompiler):
    pass
