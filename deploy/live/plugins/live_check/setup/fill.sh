#!/bin/sh
# Fills the machine environment's reference volume, mounted writable at
# $IKI_VOLUME_REFERENCE, with the same reference data every time, as a lab's setup
# downloads one release: a build of it again, after the version was lost, records the
# same contents (ADR 0373). A run proves which version it read by the version Iki
# records on its attempt, not by what the data says.
set -eu

echo "::progress 0.5 Writing the reference data"
printf 'Iki live check reference data, release 1\n' > "$IKI_VOLUME_REFERENCE/reference.txt"
echo "Wrote the reference data, release 1."
echo "::progress 1 Done"
printf '{"data_version": "Live check reference 1"}' > "$IKI_OUTPUT"
