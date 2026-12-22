"""Pattern lookups without LIKE, for patterns longer than D1 accepts (50 bytes).

LIKE folds ASCII case only, exactly as LOWER() does, so the rewrites below match the same rows.
"""

import re

from django.db.models.lookups import (
    Contains,
    EndsWith,
    IContains,
    IEndsWith,
    IExact,
    IStartsWith,
    StartsWith,
)

MAX_PATTERN_BYTES = 50
_ESCAPED = re.compile(r"\\(.)", re.DOTALL)
_CONTAINS = (True, True, "INSTR(LOWER({lhs}), LOWER(%s)) > 0")
_STARTS_WITH = (False, True, "INSTR(LOWER({lhs}), LOWER(%s)) = 1")
_ENDS_WITH = (True, False, "LOWER(SUBSTR({lhs}, -{length})) = LOWER(%s)")
# lookup class: (pattern starts with %, pattern ends with %, replacement SQL)
_FORMS = {
    IExact: (False, False, "LOWER({lhs}) = LOWER(%s)"),
    Contains: _CONTAINS,
    IContains: _CONTAINS,
    StartsWith: _STARTS_WITH,
    IStartsWith: _STARTS_WITH,
    EndsWith: _ENDS_WITH,
    IEndsWith: _ENDS_WITH,
}


def long_pattern_override(lookup, compiler, connection):
    """Return (sql, params) for a literal pattern over the limit, else None."""
    form = _FORMS.get(type(lookup))
    if form is None or not lookup.rhs_is_direct_value() or lookup.bilateral_transforms:
        return None
    _, rhs_params = lookup.process_rhs(compiler, connection)
    if len(rhs_params) != 1 or not isinstance(rhs_params[0], str):
        return None
    pattern = rhs_params[0]
    if len(pattern.encode()) <= MAX_PATTERN_BYTES:
        return None
    leading, trailing, sql = form
    text = _ESCAPED.sub(r"\1", pattern[int(leading) : len(pattern) - int(trailing)])
    lhs_sql, lhs_params = lookup.process_lhs(compiler, connection)
    return sql.replace("{lhs}", lhs_sql).replace("{length}", str(len(text))), (
        *lhs_params,
        text,
    )
