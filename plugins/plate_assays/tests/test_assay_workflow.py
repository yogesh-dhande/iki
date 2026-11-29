"""A synthetic reader matrix flows through commit to the fitted result without re-entry."""

import hashlib
import importlib
from copy import deepcopy
from pathlib import Path
from uuid import UUID, uuid5

import pytest

PLUGIN = Path(__file__).resolve().parents[1]


def uid(number):
    return str(UUID(int=number))


@pytest.fixture
def actions(monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN / "scripts"))
    return importlib.import_module("assays")


MOLAR = {"umol/L": 1e-6, "nmol/L": 1e-9}


def stored(values):
    """Values as Iki keeps and gives them to an action: a concentration in mol/L, beside the
    unit it was entered in (ADR 0316)."""
    out = dict(values)
    given = out.get("concentration")
    if isinstance(given, dict):
        out["concentration"] = given["value"] * MOLAR[given["unit"]]
        out["concentration_unit"] = given["unit"]
    return out


def plate_run(units=("umol/L",) * 8):
    rows = [
        stored(
            {
                "well": f"A{i + 1}",
                "sample": uid(5),
                "replicate": 1,
                # The same series, entered in whichever unit each well was.
                "concentration": {
                    "value": dose * MOLAR["umol/L"] / MOLAR[unit],
                    "unit": unit,
                },
            }
        )
        for i, (dose, unit) in enumerate(zip([0.25, 0.5, 1, 2, 4, 8, 16, 32], units, strict=True))
    ]
    rows.extend(
        [
            {"well": "A9", "control": "low", "replicate": 1},
            {"well": "A10", "control": "high", "replicate": 1},
        ]
    )
    return {
        "inputs": {
            "plate": [
                {
                    "id": uid(1),
                    "revision": 3,
                    "values": {
                        "size": "plate_96",
                        "assignments": rows,
                        "reader_file": uid(2),
                        "reader_format": "bmg_mars_absorbance",
                        "name": "Synthetic",
                        "procedure": "SOP-A",
                        "procedure_revision": "2",
                    },
                }
            ]
        },
        "files": {uid(2): {"path": str(PLUGIN / "tests/data/mars-96-series.csv")}},
    }


def committed_read(actions, run=None):
    run = run or plate_run()
    preview = actions.reader_output(run, commit=False)["updates"]["plate"][0]
    assert preview["require_unchanged"] and not preview["values"]["preview"]["issues"]
    run["inputs"]["plate"][0]["values"].update(preview["values"])
    result = actions.reader_output(run, commit=True)
    digest = hashlib.sha256((PLUGIN / "tests/data/mars-96-series.csv").read_bytes()).hexdigest()
    plate = run["inputs"]["plate"][0]["values"]
    assert result["updates"]["plate"] == [
        {
            "entity": uid(1),
            "require_unchanged": True,
            "values": {
                "committed": True,
                "committed_layout": {
                    "size": "plate_96",
                    "assignments": plate["assignments"],
                    "procedure": "SOP-A",
                    "procedure_revision": "2",
                    "request": None,
                },
                "committed_reads": [{"reader_file": uid(2), "sha256": digest}],
            },
        }
    ]
    *created, read = result["creates"]
    assert read["values"]["reader_format"] == "bmg_mars_absorbance/1"
    assert read["values"]["import_key"] == str(uuid5(UUID(uid(1)), digest))
    # The synthetic export's run header, as MARS wrote it.
    assert read["values"]["acquisition"] == {
        "user": "synthetic",
        "test_run": "1",
        "test_name": "Synthetic decreasing dose response",
        "date": "01/01/2025",
        "time": "00:00:00",
        "id1": "synthetic-96",
    }
    assert {row["values"]["readout"] for row in created} == {"absorbance"}
    assert all(row["values"]["signal"] is not None for row in created)
    assert not any("activity_percent" in row["values"] for row in created)
    readings = [
        {
            "id": uid(100 + i),
            "hrid": f"WME-{i:06d}",
            "revision": 1,
            "values": stored(row["values"]),
        }
        for i, row in enumerate(created, 1)
    ]
    assert [row["key"] for row in created] == [
        ref["$create"] for ref in read["values"]["measurements"]
    ]
    read["values"]["measurements"] = [m["id"] for m in readings]
    return {
        "id": uid(3),
        "revision": 1,
        "values": read["values"],
        "included": {"measurements": readings},
    }


@pytest.mark.parametrize(
    ("request_id", "kind"),
    [(None, "AssayResult"), (uid(7), "RequestedAssayResult")],
)
def test_fit_from_committed_measurements(actions, request_id, kind):
    read = committed_read(actions)
    read["values"]["request"] = request_id
    read["included"]["request"] = (
        [{"id": request_id, "covered_materials": [uid(6)]}] if request_id else []
    )
    run = {
        "run": {"requested_by": uid(8)},
        "inputs": {"read": [read], "sample": [{"id": uid(6), "entry_id": uid(5)}]},
        "params": {"exclusions": "A2: bubble"},
    }
    (fit,) = actions.fit_output(run)["creates"]
    assert fit["type"] == f"iki/plate_assays.{kind}"
    assert fit["derived_from"] == [uid(3), uid(6)]
    evidence = fit["values"]
    assert (evidence["procedure"], evidence["procedure_revision"]) == ("SOP-A", "2")
    assert evidence["fit_status"] == "fitted"
    limits = [evidence[n] for n in ("ci_low", "endpoint_value", "ci_high")]
    # In the series' unit, which the result keeps; Iki keeps each in mol/L (ADR 0316).
    assert {limit["unit"] for limit in limits} == {"umol/L"}
    low, endpoint, high = (limit["value"] for limit in limits)
    assert low < endpoint < high
    # The server pins its review: the action doesn't choose it (ADR 0302).
    assert "review_flow" not in evidence
    assert evidence["normalization"] == "none"
    assert evidence["point_count"] == 7 and len(evidence["points"]) == 8
    (excluded,) = [point for point in evidence["points"] if point["excluded_by"]]
    assert excluded == {
        "reading": uid(102),
        "reading_hrid": "WME-000002",
        "revision": 1,
        "well": "A2",
        "replicate": 1,
        "dose": 0.5,
        "dose_unit": "umol/L",
        "response": 0.866429,
        "excluded_by": uid(8),
        "exclusion_reason": "bubble",
    }
    assert evidence["measurements"] == [point["reading"] for point in evidence["points"]]
    assert evidence["fit_version"] == "4PL-OLS/1"
    with pytest.raises(ValueError, match="outside this sample"):
        actions.fit_output({**run, "params": {"exclusions": "A9: a control"}})
    with pytest.raises(ValueError, match="authenticated"):
        actions.fit_output({**run, "run": {}})


def test_a_series_entered_in_mixed_units_fits_as_one(actions):
    """Each dose is kept in mol/L, so wells entered in nmol/L and µmol/L are one series,
    fitted in the unit its first well was entered in."""
    same = actions.fit_output(fit_run(committed_read(actions)))["creates"][0]["values"]
    mixed_run = plate_run(units=("nmol/L", "umol/L") * 4)
    mixed = actions.fit_output(fit_run(committed_read(actions, mixed_run)))["creates"][0]["values"]
    assert mixed["endpoint_value"]["unit"] == "nmol/L"
    assert mixed["endpoint_value"]["value"] * 1e-9 == pytest.approx(
        same["endpoint_value"]["value"] * 1e-6, rel=1e-9
    )
    assert [p["dose"] for p in mixed["points"]][:2] == [250, 500]


def fit_run(read, **params):
    return {
        "run": {"requested_by": uid(8)},
        "inputs": {"read": [read], "sample": [{"id": uid(6), "entry_id": uid(5)}]},
        "params": params,
    }


def test_a_fit_names_its_method_and_version(actions):
    read = committed_read(actions)
    named = actions.fit_output(fit_run(read, method="4PL-OLS"))["creates"][0]["values"]
    assert named == actions.fit_output(fit_run(read))["creates"][0]["values"]
    assert named["fit_version"] == "4PL-OLS/1"
    with pytest.raises(ValueError, match="fit method this plugin ships: 4PL-OLS"):
        actions.fit_output(fit_run(read, method="5PL-WLS"))


def test_the_result_type_is_the_same_whatever_the_method(actions, monkeypatch):
    read = committed_read(actions)
    seen = []

    def local(points, endpoint):
        seen.append((len(points), endpoint))
        return {"fit_status": "unreportable", "fit_version": "local/1", "fit_reason": "test"}

    monkeypatch.setattr(actions, "methods", lambda: {"local": local})
    (made,) = actions.fit_output(fit_run(read, method="local", endpoint_kind="EC50"))["creates"]
    assert made["type"] == "iki/plate_assays.AssayResult"
    assert seen == [(8, "EC50")]
    assert made["values"]["fit_version"] == "local/1"
    assert len(made["values"]["points"]) == 8


def test_commit_requires_the_clean_preview_of_the_current_input(actions):
    run = plate_run()
    prior = actions.reader_output(run, commit=False)["updates"]["plate"][0]["values"]
    plate = run["inputs"]["plate"][0]["values"]
    plate.update(deepcopy(prior))
    plate["procedure_revision"] = "3"
    with pytest.raises(ValueError, match="current layout"):
        actions.reader_output(run, commit=True)
    plate["procedure_revision"] = "2"
    plate["assignments"][0]["concentration"] = 70
    with pytest.raises(ValueError, match="current layout"):
        actions.reader_output(run, commit=True)
    plate["assignments"].pop()
    with pytest.raises(ValueError, match="without assignments"):
        actions.reader_output(run, commit=True)
    plate["committed"] = True
    with pytest.raises(ValueError, match="keeps its layout"):
        actions.reader_output(run, commit=True)


def test_the_same_export_is_one_read(actions):
    """The same export can't be committed to a plate twice."""
    run = plate_run()
    plate = run["inputs"]["plate"][0]
    plate["values"].update(
        actions.reader_output(run, commit=False)["updates"]["plate"][0]["values"]
    )
    first = actions.reader_output(run, commit=True)
    plate["values"].update(first["updates"]["plate"][0]["values"])
    plate["revision"] += 1
    # Previewing the same export again says so, and commit refuses it.
    again = actions.reader_output(run, commit=False)["updates"]["plate"][0]["values"]["preview"]
    assert again["issues"] == [
        "This reader file is already committed to this plate. Attach the next read's file."
    ]
    plate["values"]["preview"] = again
    with pytest.raises(ValueError, match="already committed"):
        actions.reader_output(run, commit=True)


def test_a_later_read_commits_on_the_same_layout(actions, tmp_path):
    """Here the same synthetic values, re-exported with another run number."""
    run = plate_run()
    plate = run["inputs"]["plate"][0]
    plate["values"].update(
        actions.reader_output(run, commit=False)["updates"]["plate"][0]["values"]
    )
    first = actions.reader_output(run, commit=True)
    plate["values"].update(first["updates"]["plate"][0]["values"])
    later = tmp_path / "second-read.csv"
    later.write_bytes(
        (PLUGIN / "tests/data/mars-96-series.csv")
        .read_bytes()
        .replace(b"Test run no.: 1", b"Test run no.: 2")
    )
    plate["values"]["reader_file"] = uid(9)
    run["files"][uid(9)] = {"path": str(later)}
    plate["values"].update(
        actions.reader_output(run, commit=False)["updates"]["plate"][0]["values"]
    )
    second = actions.reader_output(run, commit=True)
    *_, read = second["creates"]
    assert read["values"]["acquisition"]["test_run"] == "2"
    assert read["values"]["reader_file"] == uid(9)
    assert read["values"]["import_key"] != first["creates"][-1]["values"]["import_key"]
    reads = second["updates"]["plate"][0]["values"]["committed_reads"]
    assert [r["reader_file"] for r in reads] == [uid(2), uid(9)]
