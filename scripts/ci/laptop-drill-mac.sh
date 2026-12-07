#!/usr/bin/env bash
# The laptop drill on this Mac, in one command: iki-personal installs Iki in a Lima guest
# of its own and the drill checks it end to end (scripts/ci/laptop_drill.py says what),
# then removes everything it made. No prompts, no administrator rights, nothing outside
# its own folder: its own LIMA_HOME, its own uv, Python and Chromium.
#
#   scripts/ci/laptop-drill-mac.sh INPUTS
#
# INPUTS holds the drill's inputs for this Mac's architecture: laptop-drill.yml's
# laptop-drill-inputs-ARCH artifact (the installer archives, the server images and the
# mirror's certificate) and iki-personal, built for this Mac, beside them.
#
# It works in ~/iki-drill/RUN (IKI_DRILL_ROOT moves it), and keeps only
# ~/iki-drill/laptop-drill-RUN.json, the results to send, and its log beside it. It stops
# before starting if the disk would have less than 100 GiB free (IKI_DRILL_KEEP_FREE_GIB)
# once the guest has grown. It prints a pass/fail summary, and exits 0 only if every step
# passed.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
inputs=$(cd "${1:?Name the folder of the drill inputs}" && pwd)
root=${IKI_DRILL_ROOT:-$HOME/iki-drill}
run=$(date +%Y%m%d-%H%M%S)
work="$root/$run"
results="$root/laptop-drill-$run.json"
log="$root/laptop-drill-$run.log"
# The guest's disk, sized at the minimum the guest's installer takes; the drill's tools.
disk_gib=${IKI_DRILL_DISK_GIB:-56}
needed_gib=$((disk_gib + 8))
keep_free_gib=${IKI_DRILL_KEEP_FREE_GIB:-100}
# uv 0.13.7 (published 2026-11-03), as CI pins it, for Python and Playwright.
uv_version=0.13.7
case "$(uname -m)" in
  arm64) uv_target=aarch64-apple-darwin
    uv_sha256=81b811b57e4624df7ed3aac148e0359100d9962f3d9dce00aec533dc2e086731 ;;
  x86_64) uv_target=x86_64-apple-darwin
    uv_sha256=20c47e4c1f630b8abaff8c291fa9b9aa300fef92c4fbff95adf198b55287cda7 ;;
  *) echo "Run the laptop drill on a Mac." >&2; exit 2 ;;
esac

[[ "$(uname -s)" == Darwin ]] || { echo "Run the laptop drill on a Mac." >&2; exit 2; }
for file in iki-personal inputs.json server-oci.tar mirror-ca.crt mirror.crt mirror.key; do
  [[ -f "$inputs/$file" ]] || { echo "$inputs has no $file." >&2; exit 2; }
done
mkdir -p "$root"
free_gib=$(df -g "$root" | awk 'NR == 2 { print $4 }')
if ((free_gib - needed_gib < keep_free_gib)); then
  echo "Only $free_gib GiB free: the drill needs up to $needed_gib GiB and leaves $keep_free_gib GiB free." >&2
  exit 2
fi
lima_cache="$HOME/Library/Caches/lima"
lima_cache_before=$([[ -e "$lima_cache" ]] && echo yes || echo no)
mkdir "$work"
exec > >(tee "$log") 2>&1
echo "Laptop drill on $(sw_vers -productName) $(sw_vers -productVersion) $(uname -m), $free_gib GiB free, $(date)"

cleanup() {
  local status=$?
  # The guest, if the drill's own uninstall didn't get to it, and Lima's processes: by
  # the PIDs Lima recorded under this run's LIMA_HOME, never by name.
  local limactl
  limactl=$(find "$work/drill/home/lima" -path '*/bin/limactl' 2>/dev/null | head -1 || true)
  if [[ -n "$limactl" && -d "$work/drill/home/lima-home/iki" ]]; then
    LIMA_HOME="$work/drill/home/lima-home" "$limactl" delete --force iki || true
  fi
  for pidfile in "$work"/drill/home/lima-home/*/*.pid "$work"/drill/home/lima-home/_networks/*/*.pid; do
    [[ -f "$pidfile" ]] && kill "$(cat "$pidfile")" 2>/dev/null || true
  done
  chmod -R u+w "$work" 2>/dev/null || true
  rm -rf -- "$work"
  if [[ "$lima_cache_before" == no && -e "$lima_cache" ]]; then rm -rf -- "$lima_cache"; fi
  echo "Removed $work. Results: $results"
  exit "$status"
}
trap cleanup EXIT

echo "== The drill's own uv, Python and Chromium, in $work"
curl --fail --silent --show-error --location --retry 3 -o "$work/uv.tar.gz" \
  "https://github.com/astral-sh/uv/releases/download/$uv_version/uv-$uv_target.tar.gz"
echo "$uv_sha256  $work/uv.tar.gz" | shasum -a 256 --check --quiet
tar -xzf "$work/uv.tar.gz" -C "$work"
export UV_CACHE_DIR="$work/uv-cache" UV_PYTHON_INSTALL_DIR="$work/python" \
  UV_PYTHON_BIN_DIR="$work/python-bin" UV_TOOL_DIR="$work/uv-tools" UV_NO_CONFIG=1 \
  UV_PYTHON_DOWNLOADS=automatic PLAYWRIGHT_BROWSERS_PATH="$work/browsers" \
  PIP_DISABLE_PIP_VERSION_CHECK=1
uv="$work/uv-$uv_target/uv"
"$uv" venv --quiet --python 3.13 --managed-python "$work/venv"
python="$work/venv/bin/python"
"$python" -IB "$here/laptop_drill_requirements.py" "$here/../../uv.lock" > "$work/requirements.txt"
"$uv" pip install --quiet --python "$python" --no-deps --require-hashes -r "$work/requirements.txt"
"$python" -m playwright install chromium > "$work/playwright.log" 2>&1 || { cat "$work/playwright.log"; exit 1; }

cp "$inputs/iki-personal" "$work/iki-personal"
chmod 755 "$work/iki-personal"
mkdir "$work/inputs"
for file in "$inputs"/*; do ln -s "$file" "$work/inputs/$(basename "$file")"; done
rm "$work/inputs/iki-personal"
ln -s "$work/iki-personal" "$work/inputs/iki-personal"

echo "== The drill"
status=0
"$python" -IB "$here/laptop_drill.py" --inputs "$work/inputs" --work "$work/drill" \
  --results "$results" --disk-gib "$disk_gib" ${IKI_DRILL_MEMORY_GIB:+--memory-gib "$IKI_DRILL_MEMORY_GIB"} || status=$?
exit "$status"
