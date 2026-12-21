# Tox21 firefly luciferase inhibition: apigenin and daidzein

The sample data that `iki-server load_samples --operator "$USER"` loads, and the Tox21 tutorial
(`examples/dose_response`) and the dev cluster's seed use. There is one copy, here,
so the server image carries it.

- `aid-1224835.json`: the deposit's substances (PubChem CID and SID, SMILES, InChIKey),
  the eleven shared concentrations in µM, the deposited potency (IC50) of each
  replicate, and the comparator wells, from
  [PubChem BioAssay 1224835, revision 1](https://pubchem.ncbi.nlm.nih.gov/bioassay/1224835).
- `aid-1224835-activity.csv`: the deposited normalized activity (%), signed so that
  vehicle is 0% and the inhibition control −100%, laid out as a 96-well teaching
  matrix: rows A–C apigenin and D–F daidzein (one deposited replicate a row), columns
  1–11 at 0.017–115.2 µM, and column 12 the ataluren (active) and caffeine (inactive)
  comparators at 0.435 µM. The layout is described in
  [plugins/plate_assays/data/curve-example.md](../../../../../plugins/plate_assays/data/curve-example.md).

## Source and terms

The measurements are from the NIH National Center for Advancing Translational Sciences
(NCATS) Tox21 screen, deposited in PubChem. They are U.S. government data in the public
domain; PubChem's compound structures and identifiers are likewise free to use
([NCBI policies](https://www.ncbi.nlm.nih.gov/home/about/policies/)). The Tox21
[analysis and normalization](https://doi.org/10.1038/s41598-020-60747-3) is published.
To check a value, download the four SID rows
([CSV](https://pubchem.ncbi.nlm.nih.gov/rest/pug/assay/aid/1224835/CSV?sid=144208740,144208642,170466862,144208883))
and read `Activity at <concentration> uM-Replicate_<n>`; the potencies are the
`Potency-Replicate_<n>` fields.
