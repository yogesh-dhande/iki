"""Copy the revisions the worker actually read into an experiment's signed evidence."""

from typing import Any

import iki_action as iki


def capture(run: dict[str, Any]) -> dict[str, Any]:
    experiment = run["inputs"]["experiment"][0]
    results = run["inputs"].get("results", [])
    values = experiment["values"]
    if not (
        results
        or values.get("observations")
        or values.get("attachments")
        or values.get("body")
        or values.get("native_notebook")
    ):
        raise ValueError(
            "Select results, enter a dated observation, attach evidence or "
            "record notebook content before capture."
        )

    pins = []
    for result in results:
        record_id = result["id"]
        if record_id == experiment["id"]:
            raise ValueError("An experiment cannot be its own result.")
        pin = {"result": record_id, "record_id": record_id, "record_revision": result["revision"]}
        entry_id = result.get("entry_id")
        entry_revision = result.get("entry_revision")
        if (entry_id is None) != (entry_revision is None):
            raise ValueError("This run lacks the complete registry pin. Launch a fresh capture.")
        if entry_id is not None:
            pin.update(entry_id=entry_id, entry_revision=entry_revision)
        pins.append(pin)
    return {
        "updates": {
            "experiment": [
                {
                    "entity": experiment["id"],
                    "require_unchanged": True,
                    "values": {
                        "result_pins": pins,
                        "capture_id": run["run"]["id"],
                    },
                }
            ]
        },
    }


if __name__ == "__main__":
    iki.main(capture, refuse=ValueError)
