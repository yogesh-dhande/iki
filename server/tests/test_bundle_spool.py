"""What a pass over a bundle keeps of every record goes to disk, and goes once it's done
(ADR 0400)."""

import gc
from pathlib import Path

from iki_server.bundles import spool


def _folder(store: spool.Spool) -> Path:
    (name,) = (row[2] for row in store._db.execute("PRAGMA database_list") if row[1] == "main")
    return Path(name).parent


def test_a_spool_keeps_values_by_key_and_group_in_the_order_they_came() -> None:
    with spool.Spool() as store:
        signatures = store.map("signatures")
        assert signatures.put("s1", {"record": "r2", "revision": 1}, group="r2")
        assert signatures.put("s2", {"record": "r1", "revision": 3}, group="r1")
        assert signatures.put("s3", {"record": "r2", "revision": 2}, group="r2")
        # A key keeps the value it was first given.
        assert not signatures.put("s1", {"record": "r9"}, group="r9")
        assert signatures.get("s1") == {"record": "r2", "revision": 1}
        assert signatures.get("s9") is None and "s9" not in signatures and "s2" in signatures
        assert [s["revision"] for s in signatures.group("r2")] == [1, 2]
        assert signatures.group("r9") == []
        assert [key for key, _ in signatures.items()] == ["s1", "s2", "s3"]
        assert len(signatures) == 3 and signatures.at(2) == ("s3", {"record": "r2", "revision": 2})
        # Another map of the same spool is its own.
        files = store.map("files")
        files.put("s1", "ab" * 32)
        assert files.get("s1") == "ab" * 32 and len(files) == 1
        files.replace("s1", "cd" * 32)
        assert files.get("s1") == "cd" * 32
        folder = _folder(store)
        assert folder.is_dir()
    assert not folder.exists()


def test_a_spool_let_go_of_is_deleted() -> None:
    store = spool.Spool()
    store.map("records").put("r1", None)
    folder = _folder(store)
    del store
    gc.collect()
    assert not folder.exists()
