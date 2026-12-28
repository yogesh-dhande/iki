"""Signatures are made over the same canonical JSON (RFC 8785) as the digests plugins state
with the action helper (ADR 0287): one function, tested against Iki's published vectors."""

from __future__ import annotations

import hashlib
import json

import pytest

from iki_server.signatures import proof
from iki_spec import action_helper
from iki_spec.action_helper import iki_action

VECTORS = json.loads(action_helper.VECTORS.read_text("utf-8"))["vectors"]


def test_signatures_and_plugin_digests_share_one_canonical_json() -> None:
    assert proof.canonical is iki_action.canonical
    assert proof.NotCanonical is iki_action.NotCanonical


@pytest.mark.parametrize("vector", VECTORS, ids=lambda v: v["name"])
def test_a_signed_document_is_written_as_the_vectors_say(vector: dict[str, str]) -> None:
    value = json.loads(vector["input"])
    assert proof.canonical(value) == vector["canonical"]
    assert hashlib.sha256(proof.canonical_bytes(value)).hexdigest() == vector["sha256"]
    assert proof.sha256(proof.canonical(value)) == vector["sha256"]


def test_a_conversion_is_described_with_its_numbers_as_canonical_json_writes_them() -> None:
    described = proof.described(
        [
            {
                "kind": "convert",
                "field": "mass",
                "from_unit": "g",
                "to_unit": "mg",
                "scale": "1000.0",
                "offset": 0,
            }
        ]
    )
    assert described == "`mass` converted from g to mg (× 1000)"
