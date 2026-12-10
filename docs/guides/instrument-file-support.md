# Instrument file support

Generated with the [instrument corpus](../../testdata/instruments/MANIFEST.json) on a
disposable Iki server. Every row was uploaded through signed storage and
accepted by the test scanner.

Chromium opened each Files page. The spreadsheet API tried each original file and
committed the first two rows where the generator supplies a mapping. These commits
test the record importer with a text identifier. They preserve the source file and
require a lab-specific mapping to capture the other measurements as typed fields.
The delimited-text reader can open some files outside its intended formats,
including FASTQ and the header-only FCS fixture.
The plugin column shows the worker action outputs on the stated files with staged
inputs from the corpus. Worker checks end when the action returns its output.

<!-- prettier-ignore -->
| File | Instrument | Stored media type | Metadata read | File preview | Spreadsheet import | Plugin worker output |
| --- | --- | --- | --- | --- | --- | --- |
| `mars-384-qc.csv` | Plate reader | text/csv | operator, protocol | Table | Opens as delimited text (25 columns) | PlateRead and 99 WellMeasurement records in worker output |
| `softmax-absorbance.txt` | Plate reader | text/plain | — | Download only | Opens as delimited text (6 columns) | — |
| `tecan-magellan.xlsx` | Plate reader | application/vnd.openxmlformats-officedocument.spreadsheetml.sheet | — | Table | Opens workbook (1 sheet). Needs mapping. | — |
| `biotek-gen5.txt` | Plate reader | text/plain | — | Download only | Opens as delimited text (14 columns) | — |
| `quantstudio5.eds` | qPCR | application/octet-stream | — | Download only | It's a zip, but not an Excel workbook: save it as an Excel Workbook (.xlsx). | — |
| `quantstudio-qc.xlsx` | qPCR | application/vnd.openxmlformats-officedocument.spreadsheetml.sheet | — | Table | Opens workbook (6 sheets). Needs mapping. | — |
| `biorad-cfx.csv` | qPCR | text/csv | — | Table | Imports 2 records (mapped Well) | — |
| `qs7-flex-rnasep-relative-standard-curve.txt` | qPCR | text/plain | — | Download only | Opens as delimited text (4 columns) | QuantStudio run update (16 wells) |
| `3730.ab1` | Sanger sequencing | application/x-abi | instrument, serial, instrument name, software, protocol, acquired | Chromatogram | It isn't text or a workbook: import an .xlsx workbook or a CSV file. | — |
| `310.ab1` | Sanger sequencing | application/x-abi | instrument, instrument name, software, acquired | Chromatogram | It isn't text or a workbook: import an .xlsx workbook or a CSV file. | — |
| `SRR8690267_1.fastq` | NGS | text/x-fastq | — | Download only | Opens as delimited text (1 column) | FASTQSummary (mate 1, 4 reads) |
| `SRR8690267_2.fastq` | NGS | text/x-fastq | — | Download only | Opens as delimited text (1 column) | FASTQSummary (mate 2, 4 reads) |
| `worm.bam` | NGS | application/x-bam | — | Download only | It isn't text or a workbook: import an .xlsx workbook or a CSV file. | — |
| `worm.cram` | NGS | application/octet-stream | — | Download only | It isn't text or a workbook: import an .xlsx workbook or a CSV file. | — |
| `Demultiplex_Stats.csv` | NGS | text/csv | — | Table | Imports 2 records (mapped SampleID) | — |
| `pyteomics-test.mzML` | LC-MS | application/x-mzml | acquired | Spectrum plot | Its row 107 can't be read: field larger than field limit (32768). | — |
| `BSA-FT-HCD.raw` | LC-MS | application/octet-stream | — | Download only | It isn't text or a workbook: import an .xlsx workbook or a CSV file. | — |
| `proteinGroups.txt` | Proteomics | text/plain | — | Download only | Opens as delimited text (38 columns) | ProteomicsResult and identifications artifact |
| `cyflow-cube-8.fcs` | Flow cytometry | application/vnd.isac.fcs | instrument, serial, operator | Download only | Its row 1 contains a null character. Save it as CSV UTF-8 or use an Excel workbook. | — |
| `cytek-aurora-header.fcs` | Flow cytometry | application/vnd.isac.fcs | instrument, serial, operator, acquired | Download only | Opens as delimited text (538 columns) | — |
| `miltenyi-pbs.fcs` | Flow cytometry | application/vnd.isac.fcs | instrument, serial, operator | Download only | Its row 1 isn't Windows-1252 text: save it as CSV UTF-8. | — |
| `FLIM-ModuloAlongC.ome.tiff` | Imaging | image/tiff | acquired | TIFF image | It isn't text or a workbook: import an .xlsx workbook or a CSV file. | — |
| `zeiss-drosophila.czi` | Imaging | application/x-czi | instrument, operator | Download only | Its row 1 isn't Windows-1252 text: save it as CSV UTF-8. | — |
| `nikon-arabidopsis.nd2` | Imaging | application/octet-stream | — | Download only | It isn't text or a workbook: import an .xlsx workbook or a CSV file. | — |
| `brick_chips_rh30.csv` | Balance | text/csv | — | Table | Opens as delimited text (3 columns) | — |
| `ph.csv` | pH meter | text/csv | — | Table | Opens as delimited text (3 columns) | — |
