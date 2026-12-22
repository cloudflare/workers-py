"""How many rows fit in one statement when their values can be inlined instead of bound."""

import datetime
import decimal
import uuid

from django.core.exceptions import FieldDoesNotExist
from django.db.models import Field, Model

# Half of D1's 100 KB statement limit: estimates ignore the SQL around the values.
_STATEMENT_BUDGET = 50_000
_SEPARATORS = 8


def _literal_size(value):
    """Upper bound on the bytes of a value's SQL literal, or None if it has to be bound."""
    if value is None or isinstance(value, int):
        return 20
    if isinstance(value, str):
        return None if "\x00" in value else len(value.encode()) + value.count("'") + 2
    if isinstance(value, (datetime.date, datetime.time, datetime.timedelta, uuid.UUID)):
        return 40
    if isinstance(value, decimal.Decimal):
        return max(len(str(value)), 40)
    return None


def _values(obj, field):
    if not isinstance(obj, Model):
        return [obj]
    if isinstance(field, Field):
        # JSON and third-party fields may store something larger than the attribute.
        predictable = (
            type(field).__module__.startswith("django.")
            and field.get_internal_type() != "JSONField"
        )
        return [getattr(obj, field.attname, None) if predictable else ...]
    # The deletion collector names fields of the related model; the values are this object's keys.
    values = [obj.pk]
    try:
        values.append(getattr(obj, obj._meta.get_field(field).attname, None))
    except (FieldDoesNotExist, AttributeError):
        pass
    return values


def bulk_batch_size(bound_size, fields, objs):
    """`bound_size` is the row count D1's bound-parameter limit allows, always safe to use."""
    # A field without a column of its own is a composite key.
    if not fields or any(
        isinstance(field, Field) and field.column is None for field in fields
    ):
        return bound_size
    largest = 0
    for obj in objs:
        row = _SEPARATORS
        for field in fields:
            sizes = [_literal_size(value) for value in _values(obj, field)]
            if None in sizes:
                return bound_size
            row += max(sizes) + _SEPARATORS
        largest = max(largest, row)
    return max(bound_size, _STATEMENT_BUDGET // largest) if largest else bound_size
