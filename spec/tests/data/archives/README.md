# Signed examples

Run `python3 -I -S spec/tests/data/archives/check.py` from the checkout.
You can also copy just this directory and run `python3 -I -S check.py`.
A successful check exits with status zero. The script uses only Python's
standard library, even for the public verification equation in
[RFC 8032 §5.1.7](https://www.rfc-editor.org/rfc/rfc8032#section-5.1.7).

## First generation

The writers produced these files in isolated test databases using fresh
test keys. Only public keys are kept. The keys in `first/trust.json`
stand in for the public keys a recipient obtains separately.

- [Project](first/project.tar.gz) contains a registry correction and a
  notebook entry with a file. A key rotation separates the signature on
  the original from the one on its amendment. The [log copy](first/audit-log.ndjson)
  has the corresponding events with their digests.
- [Inspection pack](first/inspection.tar.gz) includes both revisions
  selected for inspection and their PDF copies.
- [Issued report](first/report.json) has three signatures. After issuance,
  the plugin renamed `report` to `findings` and `review` to `approval`.
  Each signature has its own signed account of the changes.

Follow the [archive layout](../../../README.md) and the
[format index](../../../../docs/stored-formats.md) for the specifications.
The example script reads these tiny files into memory. Use it only with
these examples. It handles the exact field renames and JSON values here.

The [archive test](../../../../server/tests/test_frozen_formats.py) and
[report test](../../../../server/tests/test_signed_report_exports.py)
repeat the experiment. For a new generation, retain the exports from
those tests in a new directory, keep only their public keys, and add
their SHA-256s and reader checks alongside the [existing checks](../../test_frozen_archives.py).
Never regenerate an earlier directory.
