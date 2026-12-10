# Public instrument files for persona QC

[MANIFEST.json](MANIFEST.json) lists the files available to QC, with their
original sources, exact SHA-256 values, redistribution terms, attribution,
and any trimming or redaction. Paths are relative to the repository root.
Files already used by Iki's tests are referenced in place. The adjacent
[license notices](licenses/) and the notices named elsewhere in the manifest
travel with their files.

## Seed a project

Use a dev or QC deployment and an existing project whose members can run the
intended lab workflows, for example **Instrument methods and QC**. The
account loading it needs Editor or Admin access. Run these commands from the
repository root.

```sh
uv run --locked python -c 'import iki; iki.login("https://qc.example.org", scopes=("read", "write"))'
uv run --locked python scripts/instrument_corpus.py seed --project instrument-methods-and-qc
```

The SDK can also use `IKI_URL` and `IKI_TOKEN`. Pass `--url` to select an
Iki deployment for which you already have credentials. Pass `--file NAME`
to select particular files, repeating it for multiple files. The loader
prints each file's ID after Iki stores and scans it. Use those IDs to open the
files from a persona's records and actions. A rerun reuses a usable upload
of the same name and digest in that project. Run one seed process per project.

Verify the checkout offline.

```sh
uv run --locked python scripts/instrument_corpus.py verify
```

## Check Iki's file support

The [support matrix](../../docs/guides/instrument-file-support.md) records the
Files page, spreadsheet import and applicable plugin action results.
Regenerate it using the disposable server, storage and browser from the test
suite.

```sh
pnpm install --frozen-lockfile
make web test-wasm test-browsers
IKI_WRITE_INSTRUMENT_MATRIX=1 uv run --locked pytest -q server/tests/instrument_corpus_matrix.py -k chromium
```

Run the same pytest command without the environment variable to compare current
behavior to the published matrix. The light loader test uses two small files
and runs in the plain Python CI shards. It checks that a first run uploads
through signed storage, a rerun reuses the file records, and the downloaded
bytes still match the manifest. The PR lint and types job verifies the entire
manifest offline.

## Notes for persona QC

- The QuantStudio workbook is Thermo Fisher's standard-curve example. The
  QuantStudio 5 EDS is a short run from a separate source.
- The Cytek Aurora example has only the original metadata segments. The
  Sysmex and Miltenyi files also carry event data.
- The balance and pH data are the published logger CSV and measurements table
  from the same lab study. The balance CSV keeps the first 100 readings.
- The CRAM uses an external test reference from htslib. It can be uploaded on
  its own. A tool that decodes the alignments needs the original external
  reference named in the manifest.
- The paired FASTQ excerpts keep four yeast read pairs. Keep the mate order
  the filenames give when running the sequencing quality action.
