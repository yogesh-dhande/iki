"""Case-insensitive pattern matching on columns with nondeterministic collations."""

from django.db.models import Value
from django.db.models.functions import Collate
from django.db.models.lookups import IContains, IStartsWith

# PostgreSQL 17 requires a deterministic collation for LIKE. Use the root ICU locale
# on both operands so Django's uppercase conversion handles Unicode consistently.
_PATTERN_COLLATION = "und-x-icu"


def contains_text(field: str, text: str) -> IContains:
    return IContains(Collate(field, _PATTERN_COLLATION), Collate(Value(text), _PATTERN_COLLATION))


def starts_with_text(field: str, text: str) -> IStartsWith:
    return IStartsWith(Collate(field, _PATTERN_COLLATION), Collate(Value(text), _PATTERN_COLLATION))
