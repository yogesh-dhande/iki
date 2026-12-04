"""Canonicalize the binary text-array cast that PostgreSQL can distribute on restore."""

import re

# The deparser emits ordinary or E-prefixed string literals. Keep them (and quoted
# identifiers) opaque so cast-like SQL inside a value or identifier stays byte for byte.
_TOKENS = re.compile(
    r"(?P<string>[eE]'(?:[^'\\]|''|\\[\s\S])*'|'(?:[^']|'')*')"
    r'|"(?:[^"]|"")*"|::|[\w$]+|\S'
)
_VARCHAR = ("::", "character", "varying")
_TEXT_ARRAY = ("]", ")", "::", "text", "[", "]")


def _array_cast(tokens: list[re.Match[str]], start: int) -> tuple[int, str] | None:
    if tuple(token[0] for token in tokens[start : start + 3]) != ("(", "ARRAY", "["):
        return None

    at = start + 3
    elements = []
    while at + 4 <= len(tokens):
        element = tokens[at]
        if (
            element.lastgroup != "string"
            or tuple(token[0] for token in tokens[at + 1 : at + 4]) != _VARCHAR
        ):
            return None
        elements.append(f"({element[0]}::character varying)::text")
        at += 4
        if tuple(token[0] for token in tokens[at : at + 6]) == _TEXT_ARRAY:
            return at + 6, f"ARRAY[{', '.join(elements)}]"
        if at == len(tokens) or tokens[at][0] != ",":
            return None
        at += 1
    return None


def predicate(definition: str) -> str:
    """Distribute an attested binary varchar-to-text cast over a flat literal array.

    Compare all other SQL verbatim. Call only for PostgreSQL-deparsed predicates when
    pg_cast confirms the built-in binary conversion, with pg_catalog first in the path.
    """
    if ")::text[]" not in definition:
        return definition

    fragments: list[str] = []
    tail = 0
    tokens = list(_TOKENS.finditer(definition))
    for start, token in enumerate(tokens):
        if token[0] != "(" or token.start() < tail:
            continue
        if cast := _array_cast(tokens, start):
            stop, canonical = cast
            fragments.extend((definition[tail : token.start()], canonical))
            tail = tokens[stop - 1].end()
    fragments.append(definition[tail:])
    return "".join(fragments)
