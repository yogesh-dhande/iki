"""The example LIMS plugin: its manifests, and its scripts run against a fake LIMS, as a
worker runs them (an input.json in, an output.json out)."""

import importlib
import io
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from iki_spec import schemas

PLUGIN = Path(__file__).resolve().parents[1]
NAME = yaml.safe_load((PLUGIN / "plugin.yaml").read_text())["name"]
SCRIPTS = PLUGIN / "scripts"
HOST = "lims.acme.example"
TOKEN = "lims-test-token"


def test_connector_scope_and_external_id_mapping() -> None:
    def manifest(relative: str) -> dict[str, Any]:
        data: dict[str, Any] = yaml.safe_load((PLUGIN / relative).read_text())
        return data

    load = manifest("actions/import_from_lims.yaml")
    send = manifest("actions/send_to_lims.yaml")
    for action in (load, send):
        assert action["network"] == ["{settings.lims_host}"]
        assert [secret["name"] for secret in action["secrets"]] == ["LIMS_TOKEN"]
    assert load["effects"]["creates"][0]["match_on"] == "lims_id"
    assert manifest("triggers/import_nightly.yaml")["action"] == load["name"]
    assert manifest("triggers/send_renamed.yaml")["action"] == send["name"]


class FakeResponse(urllib.response.addinfourl):
    msg = "Fake LIMS"


class FakeLims:
    """The LIMS's API: proteins, a page at a time, and changes to them."""

    def __init__(self) -> None:
        self.proteins = [
            {
                "id": "P-1",
                "name": "ABL1",
                "sequence": "mkvl eic",
                "modified_at": "2026-11-01T09:00:00Z",
            },
            {"id": "P-2", "name": "", "sequence": "MKKK", "modified_at": "2026-11-12T15:30:00Z"},
            {
                "id": "P-3",
                "name": "SRC",
                "sequence": "MGSNK",
                "modified_at": "2026-11-13T08:00:00Z",
            },
        ]
        self.page = 2
        self.asked: list[tuple[str, str, dict[str, list[str]], Any]] = []
        self.failures: list[int] = []
        self.redirects: list[str] = []
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request) -> FakeResponse:
        self.requests.append(request)
        url = urllib.parse.urlsplit(request.full_url)
        assert (url.scheme, url.hostname) == ("https", HOST)
        assert url.port in (None, 443)
        assert request.get_header("Authorization") == f"Bearer {TOKEN}"
        query = urllib.parse.parse_qs(url.query)
        assert request.data is None or isinstance(request.data, bytes)
        body = json.loads(request.data) if request.data else None
        self.asked.append((request.get_method(), url.path, query, body))
        if self.failures:
            code = self.failures.pop(0)
            raise urllib.error.HTTPError(request.full_url, code, "No", Message(), None)
        if self.redirects:
            headers = Message()
            headers["Location"] = self.redirects.pop(0)
            return FakeResponse(io.BytesIO(), headers, request.full_url, 302)
        if request.get_method() == "PATCH":
            return FakeResponse(io.BytesIO(b"{}"), Message(), request.full_url, 200)
        since = query.get("modified_since", [""])[0]
        start = int(query.get("cursor", ["0"])[0])
        changed = [p for p in self.proteins if p["modified_at"] > since]
        items = changed[start : start + self.page]
        more = start + self.page < len(changed)
        answer = {"items": items, "next_cursor": str(start + self.page) if more else None}
        return FakeResponse(
            io.BytesIO(json.dumps(answer).encode()), Message(), request.full_url, 200
        )


@pytest.fixture
def lims(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Any]:
    """The plugin's scripts, loaded here with the LIMS faked."""
    import time

    monkeypatch.syspath_prepend(str(SCRIPTS))
    names = ("lims", "sync", "send")
    for name in names:
        sys.modules.pop(name, None)
    fake = FakeLims()
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", fake)
    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", fake)
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    monkeypatch.setenv("IKI_INPUT", str(tmp_path / "input.json"))
    monkeypatch.setenv("IKI_OUTPUT", str(tmp_path / "out.json"))
    (tmp_path / "out").mkdir()
    monkeypatch.setenv("IKI_OUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("LIMS_TOKEN", TOKEN)
    yield SimpleNamespace(
        sync=importlib.import_module("sync"),
        send=importlib.import_module("send"),
        fake=fake,
        slept=slept,
        dir=tmp_path,
    )
    for name in names:
        sys.modules.pop(name, None)


def given(lims: Any, run_input: dict[str, Any]) -> None:
    """Writes the run input the worker would give the script."""
    document = {"apiVersion": "iki/v1", "kind": "RunInput", **run_input}
    (lims.dir / "input.json").write_text(json.dumps(document))


def ran(lims: Any, script: Any, run_input: dict[str, Any]) -> dict[str, Any]:
    given(lims, {"settings": {"lims_host": HOST}, **run_input})
    script.main()
    output: dict[str, Any] = json.loads((lims.dir / "out.json").read_text())
    assert not list(schemas.check("run-output", output))
    return output


def test_imports_every_record_a_page_at_a_time(lims: Any) -> None:
    output = ran(lims, lims.sync, {"run": {"hrid": "RUN-000001"}})
    assert [(m, p, q) for m, p, q, _ in lims.fake.asked] == [
        ("GET", "/api/v1/proteins", {}),
        ("GET", "/api/v1/proteins", {"cursor": ["2"]}),
    ]
    first, second, third = output["creates"]
    assert first["type"] == "iki/protein.Protein"
    assert first["values"] == {"lims_id": "P-1", "sequence": "MKVLEIC", "name": "ABL1"}
    assert second["values"] == {"lims_id": "P-2", "sequence": "MKKK"}
    assert third["values"]["lims_id"] == "P-3"
    origin = first["origin"]
    assert {k: origin[k] for k in ("source", "id", "url", "version")} == {
        "source": "LIMS",
        "id": "P-1",
        "url": f"https://{HOST}/proteins/P-1",
        "version": "modified 2026-11-01T09:00:00Z",
    }
    assert output["metrics"] == {"records": 3}


@pytest.mark.parametrize("port", ["443", "0443"])
def test_same_origin_redirects_keep_credentials(lims: Any, port: str) -> None:
    client = lims.sync.Client(HOST)
    client.headers["Cookie"] = "session=example"
    lims.fake.redirects = ["next", f"https://{HOST.upper()}:{port}/final"]
    assert client.call("GET", "/proteins")["items"]
    assert [r.full_url for r in lims.fake.requests] == [
        f"https://{HOST}/api/v1/proteins",
        f"https://{HOST}/api/v1/next",
        f"https://{HOST.upper()}:{port}/final",
    ]
    assert all(r.get_header("Cookie") == "session=example" for r in lims.fake.requests)


@pytest.mark.parametrize(
    "location",
    ["https://other.example/", "//other.example/", f"https://{HOST}:8443/", f"http://{HOST}/"],
)
def test_redirects_stay_on_the_configured_https_origin(lims: Any, location: str) -> None:
    client = lims.sync.Client(HOST)
    client.headers["Cookie"] = "session=example"
    lims.fake.redirects = ["/allowed", location]
    with pytest.raises(lims.sync.LimsError):
        client.call("GET", "/proteins")
    assert [r.full_url for r in lims.fake.requests] == [
        f"https://{HOST}/api/v1/proteins",
        f"https://{HOST}/allowed",
    ]


@pytest.mark.parametrize(
    ("locations", "requests"),
    [([f"/step/{i}" for i in range(6)], 6), (["/loop", "/loop"], 2)],
)
def test_redirect_chains_end(lims: Any, locations: list[str], requests: int) -> None:
    lims.fake.redirects = locations
    with pytest.raises(lims.sync.LimsError):
        lims.sync.Client(HOST).call("GET", "/proteins")
    assert len(lims.fake.requests) == requests
    assert lims.slept == []


def test_a_scheduled_run_asks_for_what_changed_since_the_last(lims: Any) -> None:
    trigger = {
        "name": f"{NAME}.import_nightly",
        "scheduled_for": "2026-11-14T02:00:00Z",
        "since": "2026-11-12T02:00:00Z",
    }
    output = ran(lims, lims.sync, {"run": {"hrid": "RUN-000002", "trigger": trigger}})
    assert [q for _, _, q, _ in lims.fake.asked] == [{"modified_since": ["2026-11-12T02:00:00Z"]}]
    assert [c["values"]["lims_id"] for c in output["creates"]] == ["P-2", "P-3"]


def test_many_records_go_to_a_creates_file(lims: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lims.sync, "INLINE", 2)
    output = ran(lims, lims.sync, {"run": {}})
    assert output["creates_file"] == {"$file": "creates.jsonl"}
    lines = (lims.dir / "out" / "creates.jsonl").read_text().splitlines()
    assert [json.loads(line)["values"]["lims_id"] for line in lines] == ["P-1", "P-2", "P-3"]


def test_waits_and_asks_again_when_the_lims_is_busy(lims: Any) -> None:
    lims.fake.failures = [429, 503]
    output = ran(lims, lims.sync, {"run": {}})
    assert lims.slept == [2, 4]
    assert output["metrics"] == {"records": 3}


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"failures": [401]}, "::error The LIMS refused the token (401): check `LIMS_TOKEN`."),
        ({"failures": [404]}, "::error The LIMS answered 404 No."),
        ({"bad": "M1K"}, "::error P-1's sequence isn't one-letter amino acid codes."),
    ],
)
def test_what_the_lims_refuses_fails_the_run(
    lims: Any, capsys: pytest.CaptureFixture[str], change: dict[str, Any], error: str
) -> None:
    lims.fake.failures = change.get("failures", [])
    if "bad" in change:
        lims.fake.proteins[0]["sequence"] = change["bad"]
    given(lims, {"settings": {"lims_host": HOST}})
    with pytest.raises(SystemExit):
        lims.sync.main()
    assert error in capsys.readouterr().out.splitlines()


def test_without_a_token_or_a_host_it_says_which(
    lims: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LIMS_TOKEN")
    given(lims, {"settings": {"lims_host": HOST}})
    with pytest.raises(SystemExit):
        lims.sync.main()
    assert "::error The deployment hasn't set the `LIMS_TOKEN` secret." in capsys.readouterr().out
    given(lims, {"settings": {}})
    with pytest.raises(SystemExit):
        lims.send.main()
    assert "::error Set the plugin's `lims_host`" in capsys.readouterr().out


def protein(i: int, **values: Any) -> dict[str, Any]:
    return {"id": f"00000000-0000-0000-0000-{i:012d}", "hrid": f"PRT-{i:06d}", "values": values}


def test_sends_each_proteins_iki_id_and_name_to_its_record(lims: Any) -> None:
    proteins = [protein(1, lims_id="P-1", name="ABL1 kinase"), protein(2, name="Not in the LIMS")]
    output = ran(lims, lims.send, {"inputs": {"proteins": proteins}})
    assert lims.fake.asked == [
        ("PATCH", "/api/v1/proteins/P-1", {}, {"iki_id": "PRT-000001", "name": "ABL1 kinase"})
    ]
    assert output["metrics"] == {"records": 1}
    assert output["messages"] == [
        {"level": "warning", "text": "PRT-000002 has no LIMS record: skipped."}
    ]
    sent = json.loads((lims.dir / "out" / "sent.json").read_text())
    assert sent == [{"lims_id": "P-1", "fields": {"iki_id": "PRT-000001", "name": "ABL1 kinase"}}]


def test_ids_are_quoted_in_paths(lims: Any) -> None:
    ran(lims, lims.send, {"inputs": {"proteins": [protein(1, lims_id="A/../B", name="X")]}})
    assert lims.fake.asked[0][1] == "/api/v1/proteins/A%2F..%2FB"
