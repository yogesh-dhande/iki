"""The declared names for a file format work at the places that take the file."""

import gzip
import hashlib
import io
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from org_world import World, build_world
from PIL import Image
from scripts.instrument_corpus import ROOT
from test_browser_previews import gel_png, two_page_pdf
from test_file_acquired import czi_metadata_xml, make_bam, make_czi, make_sam
from test_files import add, run_tasks, send, start
from test_registrations import lab as registration_store
from test_registrations import put, register
from test_run_artifacts import aligning
from test_workers import WorkerClient, keep_connection
from workbook_files import xlsx

from iki_server.entities import registry
from iki_server.runs.models import ActionRun
from iki_server.spreadsheets.services import WORKBOOK_FORMATS
from iki_spec.model import FileFormat

__all__ = ["keep_connection", "registration_store"]

pytestmark = pytest.mark.django_db

DATA = Path(__file__).with_name("data")
OCTET_STREAM = "application/octet-stream"
CSV = b"Label,Notes\nSample 7,Measured\n"
TSV = CSV.replace(b",", b"\t")
FASTQ = b"@read-1\nACGT\n+\nIIII\n"


def image(kind: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (2, 2), (0, 69, 100)).save(out, format=kind)
    return out.getvalue()


def archive() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zipped:
        zipped.writestr("measurements.csv", CSV)
    return out.getvalue()


def excel(macro_enabled: bool = False) -> bytes:
    workbook = xlsx(("Measurements", [["Label", "Notes"], ["Sample 7", "Measured"]]))
    if not macro_enabled:
        return workbook
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zipped, zipfile.ZipFile(io.BytesIO(workbook)) as original:
        for part in original.namelist():
            data = original.read(part)
            if part == "[Content_Types].xml":
                data = data.replace(
                    b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
                    b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
                )
            zipped.writestr(part, data)
    return out.getvalue()


def data(path: str) -> Callable[[], bytes]:
    return (DATA / path).read_bytes


MOL = (
    b"Water\n  Iki\n\n"
    b"  1  0  0  0  0  0  0  0  0  0999 V2000\n"
    b"    0.0000    0.0000    0.0000 O   0  0  0  0  0  0  0  0  0  0  0  0\nM  END\n"
)

# Tiny format examples. Only the examples live here; every spelling comes from the registry.
CORE_EXAMPLES: dict[str, bytes | Callable[[], bytes]] = {
    "pdb": data("crambin.pdb"),
    "mmcif": data("AF-P01542-F1-model_v6.cif"),
    "mol": MOL,
    "sdf": MOL + b"$$$$\n",
    "mol2": (
        b"@<TRIPOS>MOLECULE\nWater\n1 0 0 0 0\nSMALL\nNO_CHARGES\n\n"
        b"@<TRIPOS>ATOM\n1 O 0.0 0.0 0.0 O.3\n"
    ),
    "xyz": b"1\nWater oxygen\nO 0.0 0.0 0.0\n",
    "cml": b'<molecule xmlns="http://www.xml-cml.org/schema"><atomArray><atom id="o1" '
    b'elementType="O"/></atomArray></molecule>',
    "smiles": b"O Water\n",
    "nucleotide_fasta": b">example\nACGT\n",
    "protein_fasta": b">example\nMELK\n",
    "fasta": b">example\nACGT\n",
    "genbank": data("AB020730.gb"),
    "snapgene": data("snapgene/sample-d.dna"),
    "fastq": FASTQ,
    "sam": lambda: make_sam([], contigs=1),
    "bam": lambda: make_bam([], contigs=1),
    "abif": data("abif/3730.ab1"),
    "vcf": (
        b"##fileformat=VCFv4.3\n##contig=<ID=one,length=10>\n"
        b"#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
        b"one\t1\t.\tA\tC\t.\tPASS\t.\n"
    ),
    "fcs": data("fcs/cyflow-cube-8.fcs"),
    "mzml": data("previews/tiny.pwiz.1.1.mzML"),
    "jcamp_dx": data("previews/pktab1.jdx"),
    "hdf5": data("formats/one-value.h5"),
    "czi": lambda: make_czi(czi_metadata_xml()),
    "nd2": (ROOT / "testdata/instruments/files/nikon-arabidopsis.nd2").read_bytes,
    "tiff": data("previews/ome_pyramid.ome.tif"),
    "jpeg": lambda: image("JPEG"),
    "png": lambda: gel_png(2, 2),
    "csv": CSV,
    "tsv": TSV,
    "json": b'{"value": 7}\n',
    "xlsx": excel,
    "xlsm": lambda: excel(macro_enabled=True),
    "xls": data("formats/one-value.xls"),
    "parquet": data("formats/one-value.parquet"),
    "pdf": two_page_pdf,
    "text": TSV,
    "gzip": lambda: gzip.compress(FASTQ, mtime=0),
    "zip": archive,
}


EXAMPLES: dict[str, bytes | Callable[[], bytes]] = {
    **{f"iki/core.{name}": example for name, example in CORE_EXAMPLES.items()},
    "acme/liquid_handling.tecan_gwl": b"A;Source;;;1;;1;\r\nD;Destination;;;1;;1;\r\nW;\r\n",
    "acme/protein.model_pdb": lambda: b"REMARK 700 MODEL CANDIDATE A\n" + data("crambin.pdb")(),
}


def sample(format: FileFormat) -> bytes:
    example = EXAMPLES.get(format.id)
    assert example is not None, f"Add an example for {format.id}"
    return example() if callable(example) else example


def test_the_catalog_exposes_desktop_software_from_core_and_plugins(world: World) -> None:
    answer = Api(world.browser("editor")).get("/formats?limit=100")
    assert answer.status_code == 200, answer.content
    catalogue = {fmt["id"]: fmt["opens_in"] for fmt in answer.json()["items"]}
    assert catalogue["iki/core.nd2"] == {
        "software": "NIS-Elements or Fiji",
        "noun": "Nikon ND2 image",
    }
    assert catalogue["acme/protein.model_pdb"] == {
        "software": "Example structure viewer",
        "noun": None,
    }
    assert catalogue["iki/core.csv"] is None


def test_samples_cover_the_format_catalog() -> None:
    catalog = registry.file_formats()
    assert catalog.formats.keys() == EXAMPLES.keys()


def variants(format: FileFormat) -> Iterator[tuple[str, str]]:
    for suffix in format.extensions:
        for media in format.media_types:
            # Check every spelling and send at least one uppercase instance for every suffix.
            yield f"input{suffix}", media
        yield f"input{suffix.upper()}", format.canonical
    for media in format.media_types:
        # The same declared type also works without a useful filename.
        yield "data", media


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "format" not in metafunc.fixturenames:
        return
    formats = list(registry.file_formats().formats.values())
    if "sheet_format" in metafunc.fixturenames:
        formats = [f for f in formats if f.id in WORKBOOK_FORMATS]
    metafunc.parametrize("format", formats, ids=lambda f: f.id)


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def sheet_format() -> None:
    """Restrict the cases to the catalog entries the spreadsheet importer offers."""


def upload(api: Api, world: World, content: bytes, name: str, media: str) -> dict[str, Any]:
    begun = start(api, world, content, name=name, media_type=media)
    assert begun.status_code == 201, begun.content
    send(begun.json(), content)
    ref = f"/uploads/{begun.json()['id']}"
    completed = api.post(f"{ref}/complete")
    assert completed.status_code == 202, completed.content
    run_tasks()
    status = api.get(ref)
    assert status.status_code == 200, status.content
    return dict(status.json())


def register_in_place(
    api: Api, world: World, store: dict[str, Any], content: bytes, name: str, media: str
) -> dict[str, Any]:
    # Versions distinguish files with the same spelling and different claims.
    uri, version = put(store, name, content)
    begun = register(api, world, uri, version=version, media_type=media)
    assert begun.status_code == 202, begun.content
    run_tasks()
    status = api.get(f"/registrations/{begun.json()['id']}")
    assert status.status_code == 200, status.content
    return dict(status.json())


def test_each_declared_extension_and_media_type_can_be_added_or_registered(
    world: World, format: FileFormat, registration_store: dict[str, Any]
) -> None:
    api = Api(world.browser("editor"))
    content = sample(format)
    cases = list(variants(format))
    # Ask the filename alone to identify the format in a separate request. The first
    # declaration owns a shared suffix without a MIME hint (e.g. .fa).
    for suffix in format.extensions:
        first = next(f for f in registry.file_formats().formats.values() if suffix in f.extensions)
        if first.id == format.id:
            cases.append((f"without-media{suffix.upper()}", OCTET_STREAM))
    for name, media in cases:
        added = upload(api, world, content, name, media)
        registered = register_in_place(api, world, registration_store, content, name, media)
        for result in (added, registered):
            assert result["state"] == "ready", (format.id, name, media, result)
            assert result["file"]["name"] == name
            assert result["file"]["media_type"] == format.canonical
        assert added["file"]["sha256"] == registered["file"]["sha256"]


def mismatching_content(format: FileFormat) -> bytes:
    other = "iki/core.jpeg" if format.id == "iki/core.png" else "iki/core.png"
    return sample(registry.file_formats().formats[other])


def test_wrong_bytes_are_refused_with_a_reason(
    world: World, format: FileFormat, registration_store: dict[str, Any]
) -> None:
    api = Api(world.browser("editor"))
    name = "measurement" + next(iter(format.extensions), "")
    # Signature-less formats can be stored by their stated type. A contradiction with an
    # identifiable format must still be refused. Signed formats also require their own magic.
    wrong = mismatching_content(format)
    for content in (wrong, b"Not the instrument file") if format.signatures else (wrong,):
        added = upload(api, world, content, name, format.canonical)
        registered = register_in_place(
            api, world, registration_store, content, name, format.canonical
        )
        for result in (added, registered):
            assert result["state"] == "failed" and result["file"] is None, result
            assert "signature" in result["error"] or format.canonical in result["error"], result


def import_sheet(api: Api, world: World, file: str) -> dict[str, Any]:
    begun = api.post(
        f"/projects/{world.project.pk}/spreadsheet-imports",
        {
            "file": file,
            "type": "acme/protein.Sample",
        },
    )
    assert begun.status_code == 201, begun.content
    run_tasks()
    response = api.get(f"/spreadsheet-imports/{begun.json()['id']}")
    assert response.status_code == 200, response.content
    return dict(response.json())


@pytest.mark.usefixtures("sheet_format", "s3")
def test_each_offered_workbook_spelling_can_be_imported(world: World, format: FileFormat) -> None:
    api = Api(world.browser("editor"))
    for name, media in variants(format):
        added = add(api, world, sample(format), name=name, media_type=media)
        read = import_sheet(api, world, added["file"]["id"])
        assert read["state"] == "mapping", (format.id, name, media, read)
        assert read["sheets"][0]["rows"] == 2
    # The generic upload accepts unknown bytes for these formats; the workbook reader
    # rejects the same file at its parsing boundary and says why to the person importing.
    wrong = add(
        api,
        world,
        b"not a workbook\x00",
        name="report" + format.extensions[0],
        media_type=format.canonical,
    )
    refused = import_sheet(api, world, wrong["file"]["id"])
    assert refused["state"] == "failed" and "workbook" in refused["error"], refused


def worker_upload(
    pod: WorkerClient,
    job: dict[str, Any],
    route: str,
    content: bytes,
    media: str,
    **name: str,
) -> dict[str, Any]:
    begun = pod.report(
        job,
        route,
        **name,
        media_type=media,
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    assert begun.status_code == 201, begun.content
    send(begun.json(), content)
    path = f"uploads/{begun.json()['id']}/complete"
    completed = pod.report(job, path)
    assert completed.status_code in (200, 202), completed.content
    run_tasks()
    status = pod.report(job, path)
    assert status.status_code == 200, status.content
    return dict(status.json())


@pytest.mark.usefixtures("s3")
def test_a_worker_can_send_each_format_as_a_result_file_or_an_artifact(
    world: World, format: FileFormat
) -> None:
    pod, run, job = aligning(world)
    kept = ActionRun.objects.get(pk=run["id"])
    # This action accepts any filename in its results directory for the format check.
    kept.spec = {**kept.spec, "artifacts": ["results/*"]}
    kept.save(update_fields=["spec"])
    api = Api(world.browser("editor"))
    content = sample(format)
    paths = set()
    for index, (name, media) in enumerate(variants(format)):
        filename = f"{index}-{name}"
        result = worker_upload(pod, job, "uploads", content, media, name=filename)
        assert result["state"] == "ready", (filename, media, result)
        file = api.get(f"/files/{result['file']}")
        assert file.status_code == 200, file.content
        assert file.json()["media_type"] == format.canonical
        path = f"results/{filename}"
        artifact = worker_upload(pod, job, "artifacts", content, media, path=path)
        assert artifact["state"] == "ready", (path, media, artifact)
        paths.add(path)
    listed = api.every(f"/runs/{run['id']}/artifacts")
    assert {item["path"] for item in listed} == paths
    assert all(item["media_type"] == format.canonical for item in listed)
    wrong = mismatching_content(format)
    filename = "wrong" + next(iter(format.extensions), "")
    for route, names in (
        ("uploads", {"name": filename}),
        ("artifacts", {"path": f"results/{filename}"}),
    ):
        refused = worker_upload(pod, job, route, wrong, format.canonical, **names)
        assert refused["state"] == "failed" and refused["file"] is None, refused
        assert format.canonical in refused["error"], refused


@pytest.mark.usefixtures("s3")
@pytest.mark.parametrize(
    ("action", "content"),
    [
        ("acme/protein.import_samples", b"label,purity\nSample 7,97.25\n"),
        ("acme/protein.import_proteins", b">protein-7\nMEQLK\n"),
    ],
)
def test_a_file_import_can_start_with_each_format_it_offers(
    world: World, action: str, content: bytes
) -> None:
    api = Api(world.browser("editor"))
    catalog = registry.file_formats()
    offered = [
        format for format in catalog.formats.values() if action in catalog.parsers(format.id)
    ]
    assert offered
    path = f"/actions/{action}/runs"
    for format in offered:
        for name, media in variants(format):
            file = add(api, world, content, name=name, media_type=media)["file"]
            made = api.post(
                path,
                {
                    "project": str(world.project.pk),
                    "params": {"file": file["id"]},
                },
            )
            assert made.status_code == 201, (format.id, name, media, made.content)
            assert made.json()["files"][file["id"]]["media_type"] == format.canonical
    wrong = add(api, world, gel_png(2, 2), name="unrelated.png", media_type="image/png")["file"]
    denied = api.post(path, {"project": str(world.project.pk), "params": {"file": wrong["id"]}})
    assert denied.status_code == 422, denied.content
    assert "image/png" in str(denied.json()["errors"])
