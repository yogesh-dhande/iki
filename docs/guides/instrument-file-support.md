# Instrument file support

Generated with the [instrument corpus](../../testdata/instruments/MANIFEST.json) on a
disposable Iki server. Every row was uploaded through signed storage and
accepted by the test scanner. The RAW browser row repeats the API upload with
Chromium reporting `image/x-panasonic-rw`.

Chromium opened each Files page. The spreadsheet API tried each original file and
committed the first two rows where the generator supplies a mapping. These commits
test the record importer with a text identifier. They preserve the source file and
require a lab-specific mapping to capture the other measurements as typed fields.
The plugin column shows the worker action outputs on the stated files with staged
inputs from the corpus. Worker checks end when the action returns its output.

<!-- prettier-ignore -->
| File | Instrument | Stored media type | Metadata read | File preview | Spreadsheet import | Plugin worker output |
| --- | --- | --- | --- | --- | --- | --- |
| `mars-384-qc.csv` | Plate reader | text/csv | operator, protocol | Table | Opens as delimited text (25 columns) | PlateRead and 99 WellMeasurement records in worker output |
| `softmax-absorbance.txt` | Plate reader | text/plain | — | Download only | Opens as delimited text (6 columns) | — |
| `tecan-magellan.xlsx` | Plate reader | application/vnd.openxmlformats-officedocument.spreadsheetml.sheet | — | Table | Opens workbook (1 sheet). Needs mapping. | — |
| `biotek-gen5.txt` | Plate reader | text/plain | — | Download only | Opens as delimited text (14 columns) | — |
| `quantstudio5.eds` | qPCR | application/octet-stream | — | Download only | Its format is unknown. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `quantstudio-qc.xlsx` | qPCR | application/vnd.openxmlformats-officedocument.spreadsheetml.sheet | — | Table | Opens workbook (6 sheets). Needs mapping. | — |
| `biorad-cfx.csv` | qPCR | text/csv | — | Table | Imports 2 records (mapped Well) | — |
| `qs7-flex-rnasep-relative-standard-curve.txt` | qPCR | text/plain | — | Download only | Opens as delimited text (4 columns) | QuantStudio run update (16 wells) |
| `3730.ab1` | Sanger sequencing | application/x-abi | instrument, serial, instrument name, software, protocol, acquired | Chromatogram | This file is in ABI trace format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `310.ab1` | Sanger sequencing | application/x-abi | instrument, instrument name, software, acquired | Chromatogram | This file is in ABI trace format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `SRR8690267_1.fastq` | NGS | text/x-fastq | — | Download only | This file is in FASTQ format. Register the FASTQ file as part of a read set. | FASTQSummary (mate 1, 4 reads) |
| `SRR8690267_2.fastq` | NGS | text/x-fastq | — | Download only | This file is in FASTQ format. Register the FASTQ file as part of a read set. | FASTQSummary (mate 2, 4 reads) |
| `worm.bam` | NGS | application/x-bam | — | Download only | This file is in BAM format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `worm.cram` | NGS | application/octet-stream | — | Download only | Its format is unknown. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `Demultiplex_Stats.csv` | NGS | text/csv | — | Table | Imports 2 records (mapped SampleID) | — |
| `pyteomics-test.mzML` | LC-MS | application/x-mzml | acquired | Spectrum plot | This file is in mzML format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `BSA-FT-HCD.raw` | LC-MS | application/x-thermo-raw | — | Download only | This file is in Thermo RAW format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `BSA-FT-HCD.raw` (browser upload) | LC-MS | application/x-thermo-raw | — | Download only | This file is in Thermo RAW format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `proteinGroups.txt` | Proteomics | text/plain | — | Download only | Opens as delimited text (38 columns) | ProteomicsResult and identifications artifact |
| `cyflow-cube-8.fcs` | Flow cytometry | application/vnd.isac.fcs | instrument, serial, operator, event count 725, parameter count 10, event data present | Download only | This file is in FCS format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `cytek-aurora-header.fcs` | Flow cytometry | application/vnd.isac.fcs | instrument, serial, operator, event count 20000, parameter count 27, event data absent, acquired | Download only | This file is in FCS format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `miltenyi-pbs.fcs` | Flow cytometry | application/vnd.isac.fcs | instrument, serial, operator, event count 10000, parameter count 19, event data present | Download only | This file is in FCS format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `FLIM-ModuloAlongC.ome.tiff` | Imaging | image/tiff | acquired | TIFF image | This file is in TIFF format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `zeiss-drosophila.czi` | Imaging | application/x-czi | instrument, operator | Download only | This file is in Zeiss CZI format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `nikon-arabidopsis.nd2` | Imaging | application/x-nd2 | — | Download only | This file is in Nikon ND2 format. Choose an Excel workbook (.xlsx or .xlsm), CSV, or delimited text file. | — |
| `brick_chips_rh30.csv` | Balance | text/csv | — | Table | Opens as delimited text (3 columns) | — |
| `ph.csv` | pH meter | text/csv | — | Table | Opens as delimited text (3 columns) | — |
