"""Whether a statement locks entity rows ``FOR UPDATE`` (ADR 0334).

Every test runs under a guard (conftest's ``_entity_locks_take_no_key``) that refuses one:
an entity's references are foreign keys whose checks take ``FOR KEY SHARE`` of the row,
which only ``FOR UPDATE`` waits for, so a change locks the entities it changes ``FOR NO
KEY UPDATE`` (``select_for_update(no_key=True)``). Only a transaction changing an entity's
key would need ``FOR UPDATE``, and none does: its key is its ID
(``test_entity_locks.test_an_entitys_only_key_is_its_id``).
"""

import re

ENTITY = '"iki_entity"'
#: Django's row lock clause, last in a statement: the tables ``OF`` names, if it names some.
_LOCK = re.compile(r" FOR UPDATE(?: OF (?P<of>.+?))?(?: NOWAIT| SKIP LOCKED)?\s*$", re.S)
#: A table the statement's own rows come from, which a lock without ``OF`` locks.
_FROM = re.compile(r'\b(?:FROM|JOIN) "iki_entity"(?:\s|$)')
_PARENTHESIZED = re.compile(r"\([^()]*\)")


def _outer(sql: str) -> str:
    """``sql`` without its subqueries, whose rows a lock without ``OF`` doesn't lock."""
    while True:
        stripped = _PARENTHESIZED.sub("", sql)
        if stripped == sql:
            return sql
        sql = stripped


def locks_entities_for_update(sql: str) -> bool:
    """Whether ``sql`` locks ``iki_entity`` rows ``FOR UPDATE``: by name in ``OF``, or as a
    table its rows come from when it names none. ``FOR NO KEY UPDATE`` doesn't."""
    if " FOR UPDATE" not in sql:
        return False
    lock = _LOCK.search(sql)
    if lock is None:
        return False
    if lock["of"] is not None:
        return ENTITY in lock["of"]
    return _FROM.search(_outer(sql[: lock.start()])) is not None
