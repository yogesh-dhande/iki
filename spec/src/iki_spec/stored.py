"""Read the format marker on stored plugin declarations (ADR 0383)."""

from typing import Any


def read_v1(document: dict[str, Any], boundary: str) -> dict[str, Any]:
    """Return the format-1 payload. Snapshots predating the marker use the same layout."""
    version = document.get("format_version", 1)
    if type(version) is not int or version != 1:
        raise ValueError(f"Unsupported {boundary} format_version {version!r}. This reader knows 1.")
    return {key: value for key, value in document.items() if key != "format_version"}
