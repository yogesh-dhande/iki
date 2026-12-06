#!/usr/bin/env bash
# The full merge gate, run on the VM from a trial-merge worktree. IKI_DEVCI=1 adds make dev-ci (vm-run passes IKI_* through).
#
# Every check of the old one-after-another gate, in three phases:
#   1. setup (make setup, test-wasm, the web build and its size budgets, browsers), the
#      first-party trees and the drift check, in turn: what follows reads what they build or
#      regenerate;
#   2. the quick checks at once: ESLint, Prettier, tsc, ruff, mypy, the worker's build, the docs
#      tests and a few fast invariant tests (FAST_TESTS_RC; they run again in their suites);
#   3. if all of that passed, the long steps: make dev-ci in the run's other slot (vm-run's
#      IKI_SLOTS, two by default), and beside it Vitest, and the plugin examples, the other
#      pytest suites and make test-pr in turn. One failing doesn't stop the others, so a gate
#      reports every failure. If phase 1 or 2 failed, each long step prints a SKIPPED line.
# Each step prints its usual lines (TREES_OK, DRIFT_DONE, WEB_RC, WEBCHECKS_RC, PYCHECKS_RC, the
# suites' summaries, DOCS_TESTS_DONE, PYTEST_RC, DEVCI_RC, ...) when it ends, then a [gate] line
# with its time; its full output is in its own log (the directory is printed first). Last comes
# GATE_EXIT=<0 or 1>, which is also the exit status.
#
# What runs at once mustn't meet:
#  - make dev-ci runs from a copy of this tree outside it (a git worktree with the same index and
#    files, and no ignored ones, as CI's fresh checkout): its image builds write Docker-built
#    WebAssembly modules into spec/src, which the tests running beside it read;
#  - and in another slot (iki-vm slot-run: its own network namespace and Docker daemon): Docker
#    building images and starting containers changes the network interfaces of its namespace,
#    and Chromium fails the browser tests' requests in flight (net::ERR_NETWORK_CHANGED). For the
#    same reason the steps that start containers (the examples, the suites) go one at a time, as
#    they always did. A run of one slot has dev-ci after them.
set -u
T0=$(date +%s)
W=${PYTEST_XDIST_AUTO_NUM_WORKERS:-8}
here=$PWD
# On the VM, in the run's own directory (removed with the job's records); elsewhere in TMPDIR.
base=${TMPDIR:-/tmp}; [[ -n "${IKI_VM_RUN:-}" && -d "${XDG_RUNTIME_DIR:-}" ]] && base=$XDG_RUNTIME_DIR
logs=$(mktemp -d "$base/iki-gate.XXXXXX") || { echo "GATE_EXIT=1"; exit 1; }
: >"$logs/.print"

mm() { printf '%dm%02ds' $(($1 / 60)) $(($1 % 60)); }
clock() { TZ=America/Los_Angeles date +%H:%M:%S; }
# Whole blocks, one at a time: steps end together.
out() { flock "$logs/.print" cat; }
echo "[gate] $(clock) $(nproc) cores, $W pytest workers${IKI_VM_SLOT:+, slot $IKI_VM_SLOT}; step logs in $logs on $(hostname -s)"

declare -A RC=()
pids=()
# run <name> <function>: the function gets its log's path, prints its result lines, and returns
# its status. In the background; finish waits for the lot.
one() { # one <name> <function>: in the foreground
  local name=$1 fn=$2
  (
    b=$(date +%s)
    "$fn" "$logs/$name.log" >"$logs/$name.report" 2>&1; rc=$?
    e=$(date +%s)
    echo "$rc" >"$logs/$name.rc"
    { cat "$logs/$name.report"
      echo "[gate] $(clock) $name $( ((rc)) && echo FAILED || echo passed ) in $(mm $((e - b))) (at +$(mm $((e - T0))))"
    } | out
  )
}
run() { one "$@" & pids+=($!); names+=("$1"); }
# in_turn <name> <function> [<name> <function>]...: one after another, in the background
in_turn() {
  ( while (( $# )); do one "$1" "$2"; shift 2; done ) & pids+=($!)
  while (( $# )); do names+=("$1"); shift 2; done
}
names=()
finish() {
  local n
  wait "${pids[@]}"; pids=()
  for n in "${names[@]}"; do RC[$n]=$(cat "$logs/$n.rc" 2>/dev/null || echo 1); done
  names=()
}
failed() { local n f=""; for n in "${!RC[@]}"; do [[ "${RC[$n]}" != 0 ]] && f="$f $n"; done; echo "${f# }"; }
# The status of several commands run at once that the old gate ran as `a && b && c`, and their
# combined output as it would have been: each one's up to the first that failed.
chain() { # chain <out> <log>...
  local o=$1 l r; shift; : >"$o"
  for l in "$@"; do cat "$l" >>"$o"; r=$(cat "$l.rc"); [[ "$r" != 0 ]] && return "$r"; done
  return 0
}
bg() { "$@" >"$__log" 2>&1; echo $? >"$__log.rc"; }

# --- 1. Setup, the trees, drift --------------------------------------------------------------
setup() {
  local b s rc=0 c
  for c in "make setup" "make -s test-wasm" "make web" "make -s test-browsers"; do
    b=$(date +%s)
    $c >"$1.${c##* }" 2>&1; s=$?
    echo "[gate] $(clock) setup: $c in $(mm $(($(date +%s) - b)))" >&2
    if [[ $s != 0 ]]; then
      rc=$s; echo "SETUP_FAILED"; echo "$c failed:"; tail -25 "$1.${c##* }"
      [[ "$c" == "make setup" ]] && return 2 # nothing can run without it
      break
    fi
  done
  return $rc
}
b=$(date +%s); setup "$logs/setup.log" >"$logs/setup.report" 2>&1; RC[setup]=$?
cat "$logs/setup.report"
echo "[gate] $(clock) setup $( ((RC[setup])) && echo FAILED || echo passed ) in $(mm $(($(date +%s) - b)))"

LONG="vitest:WEB_RC plugin-examples:plugin_examples other-suites:other_suites server-tests:PYTEST_RC"
[[ "${IKI_DEVCI:-${DEVCI:-0}}" = 1 ]] && LONG="$LONG dev-ci:DEVCI_RC"
skip_long() {
  local s; for s in $LONG; do echo "SKIPPED ${s%%:*} (${s#*:}): $1"; done
}
end() {
  local f; f=$(failed)
  [[ -n "$f" ]] && echo "[gate] failed: $f"
  echo "[gate] total $(mm $(($(date +%s) - T0)))"
  if [[ -n "$f" ]]; then echo "GATE_EXIT=1"; exit 1; fi
  echo "GATE_EXIT=0"; exit 0
}
if [[ ${RC[setup]} == 2 ]]; then
  for s in trees drift webchecks pychecks worker-build docs-tests fast-tests; do echo "SKIPPED $s: make setup failed"; done
  skip_long "make setup failed"; end
fi

b=$(date +%s)
uv run scripts/first_party_trees.py --check >"$logs/trees.log" 2>&1; RC[trees]=$?
if [[ ${RC[trees]} == 0 ]]; then echo TREES_OK; else tail -20 "$logs/trees.log"; fi
echo "[gate] $(clock) trees in $(mm $(($(date +%s) - b)))"

b=$(date +%s)
make -s core client protocol >"$logs/drift.log" 2>&1; mrc=$?
drift=$(git status --porcelain | grep -v '^??')
[[ -n "$drift" ]] && echo "$drift"
[[ $mrc != 0 ]] && { echo "make core client protocol failed:"; tail -20 "$logs/drift.log"; }
echo DRIFT_DONE
RC[drift]=0; [[ -n "$drift" || $mrc != 0 ]] && RC[drift]=1
echo "[gate] $(clock) drift $( ((RC[drift])) && echo FAILED || echo passed ) in $(mm $(($(date +%s) - b)))"

# --- 2. The quick checks ---------------------------------------------------------------------
webchecks() {
  local d=$1.d; mkdir -p "$d"
  __log=$d/lint bg pnpm -s lint & __log=$d/prettier bg pnpm -s format:check &
  __log=$d/tsc bg pnpm -s -r typecheck & wait
  chain "$1" "$d/lint" "$d/prettier" "$d/tsc"; local rc=$?
  [ $rc -ne 0 ] && grep -aE 'error|✖|\[warn\]' "$1" | head -20; echo WEBCHECKS_RC=$rc; return $rc
}
pychecks() {
  local d=$1.d; mkdir -p "$d"
  __log=$d/ruff bg uv run ruff check & __log=$d/format bg uv run ruff format --check &
  __log=$d/mypy bg uv run mypy & wait
  chain "$1" "$d/ruff" "$d/format" "$d/mypy"; local rc=$?
  # Ruff names each finding's file on the line after its code (" --> path:line:col").
  [ $rc -ne 0 ] && grep -aE 'error|would reformat|would be reformatted|Found|^[A-Z]+[0-9]+ |^unformatted:|^ *--> ' "$1" | head -30; echo PYCHECKS_RC=$rc; return $rc
}
worker_build() {
  (cd worker && cargo build -q) >"$1" 2>&1; local rc=$?
  tail -2 "$1"
  # The examples run a copy: make test-pr's own `cargo build -p iki-worker` may relink this one.
  [[ $rc == 0 ]] && cp worker/target/debug/iki-worker "$logs/iki-worker"
  return $rc
}
docs_tests() {
  local pv rc
  pv=$(sed -n '/^name = "pytest"$/{n;p;}' uv.lock | cut -d'"' -f2)
  PYTHONPATH=scripts/ci uv run --no-project --with "pytest==$pv" pytest -q -p no:cacheprovider -p pytest_gate_skips -c /dev/null --rootdir . docs/tests >"$1" 2>&1; rc=$?
  grep -E '^(FAILED|ERROR)|passed|failed' "$1" | tail -4; echo DOCS_TESTS_DONE; return $rc
}
# Invariants agents' changes break most (the API's access matrix and inventories, problem codes,
# migrations, their anchors and makemigrations --check), run first so a failing gate stops within
# minutes; their suites run them again. Those needing a database wait for one to be set up (about
# three minutes, whatever the number of workers), so one worker runs them while the rest check the
# plugins' migrations.
FAST_DB_TESTS=(
  server/tests/test_api_access.py::test_every_operation_is_in_the_matrix
  server/tests/test_api_access.py::test_no_two_schemas_share_a_name
  server/tests/test_api_access.py::test_every_operation_documents_its_summary
  server/tests/test_api.py::test_no_two_schemas_share_a_name
  server/tests/test_api.py::test_every_collection_is_a_page
  server/tests/test_api.py::test_every_change_to_something_with_a_revision_names_it_and_says_so
  server/tests/test_problems.py::test_every_code_the_server_gives_a_problem_is_declared
  server/tests/test_problems.py::test_every_member_the_server_gives_a_problem_is_one_its_code_declares
  server/tests/test_problems.py::test_every_problem_the_server_gives_carries_what_its_code_always_does
  server/tests/test_problems.py::test_each_operation_names_the_problems_its_shape_implies
  server/tests/test_problems.py::test_retry_after_comes_with_exactly_the_codes_that_say_so
  server/tests/test_token_reach.py::test_every_stream_is_accounted_for
  server/tests/test_token_reach.py::test_what_it_reaches_is_in_the_api
  server/tests/test_org_access.py::test_every_org_audit_and_settings_url_is_in_the_matrix
  server/tests/test_worker_idor.py::test_every_job_route_is_fuzzed
  server/tests/test_admin_area.py::test_every_page_of_the_area_is_under_admin
  server/tests/test_admin_area.py::test_the_sidebars_items_are_pages_and_the_app_routes_those_it_says
  server/tests/test_migration_anchors.py
  server/tests/test_core.py::test_models_and_migrations_are_in_sync
)
FAST_PLAIN_TESTS=(
  server/tests/test_first_party_plugins.py::test_it_is_valid_and_its_migrations_are_current
  spec/tests/test_migration_api.py
)
fast_tests() {
  local n=$(( W / 2 )); (( n < 1 )) && n=1
  uv run pytest -q -n 0 "${FAST_DB_TESTS[@]}" >"$1.db" 2>&1 & local p=$!
  uv run pytest -q -n "$n" --dist worksteal "${FAST_PLAIN_TESTS[@]}" >"$1.plain" 2>&1; local rc=$?
  wait $p; local r=$?; (( rc )) || rc=$r
  cat "$1.db" "$1.plain" >"$1"
  grep -hE '^(FAILED|ERROR)|passed|failed' "$1.db" "$1.plain" | tail -12; echo FAST_TESTS_RC=$rc; return $rc
}
run webchecks webchecks; run pychecks pychecks; run worker-build worker_build
run docs-tests docs_tests; run fast-tests fast_tests
finish

if [[ -n "$(failed)" ]]; then skip_long "an earlier check failed ($(failed))"; end; fi

# --- 3. The long steps -----------------------------------------------------------------------
vitest() {
  pnpm -s test -- --maxWorkers="$W" >"$1" 2>&1; local rc=$?
  grep -E 'Test Files|FAIL' "$1"; echo WEB_RC=$rc; return $rc
}
plugin_examples() {
  IKI_WORKER=$logs/iki-worker uv run scripts/ci/check_plugin_examples.py >"$1" 2>&1; local rc=$?
  tail -2 "$1"; return $rc
}
other_suites() {
  # Every pyproject testpath but server/tests (make test-pr) and docs/tests (above).
  uv run pytest -q plugins/*/tests spec/tests cli/tests codegen/tests sdk/python/tests deploy/helm/iki/tests deploy/dev/tests deploy/live deploy/gcp/tests deploy/aws/tests scripts/ci/tests -n auto >"$1" 2>&1; local rc=$?
  grep -E '^(FAILED|ERROR)|passed|failed' "$1" | tail -8; return $rc
}
server_tests() {
  make -s test-pr >"$1" 2>&1; local rc=$?
  grep -v '^{' "$1" | grep -E '^(FAILED|ERROR)|passed|failed' | tail -30; echo PYTEST_RC=$rc; return $rc
}
devci_tree() { # a git worktree at $1 with this one's HEAD, index and files
  git worktree add -q --no-checkout --detach "$1" HEAD || return 1
  cp "$(git rev-parse --git-path index)" "$(git -C "$1" rev-parse --git-path index)" || return 1
  git ls-files -z --cached --others --exclude-standard |
    python3 -I -c '
import os, sys
seen = set(); out = sys.stdout.buffer
for p in sys.stdin.buffer.read().split(b"\0"):
    if p and p not in seen and os.path.lexists(p):
        seen.add(p); out.write(p + b"\0")' | rsync -a -0 --files-from=- ./ "$1/" || return 1
  git -C "$1" update-index -q --refresh >/dev/null 2>&1
  return 0
}
dev_ci() {
  local dl="$here/.devci.log" tree rc
  tree=$(mktemp -u "$base/iki-devci.XXXXXX")
  if ! devci_tree "$tree" >"$1" 2>&1; then
    echo "DEVCI_RC=1"; echo "couldn't copy the tree for dev-ci:"; tail -20 "$1"; rc=1
  else
    # Where the old gate's failed run kept the cluster's logs: under this tree's build/dev/ci-logs.
    # .devci.log as ever, and a copy with each line's time (Pacific) in this step's log directory.
    aside "$tree" make dev-ci DEV_CI_LOGS="$here/build/dev/ci-logs/dev-ci-$(date -u +%Y%m%dT%H%M%SZ)" 2>&1 |
      tee "$dl" | TZ=America/Los_Angeles python3 -Iuc '
import sys, time
for line in sys.stdin:
    sys.stdout.write(time.strftime("%H:%M:%S ") + line)' >"$1.timed"; rc=${PIPESTATUS[0]}
    echo DEVCI_RC=$rc
    if [ $rc != 0 ]; then grep -iE "error|fail|Traceback" "$dl" | tail -25; tail -40 "$dl"; fi
  fi
  git worktree remove --force "$tree" >>"$1" 2>&1 || { rm -rf "$tree"; git worktree prune; }
  return $rc
}
# The run's other slot (iki-vm's IKI_VM_SLOTS lists the run's slots, its own first).
aside_slot=""
if [[ -n "${IKI_VM_RUN:-}" && "${IKI_VM_SLOTS:-}" == *,* ]]; then
  aside_slot=${IKI_VM_SLOTS#*,}; aside_slot=${aside_slot%%,*}
fi
aside() { # aside <dir> <command...>: in the other slot if the run has one
  local dir=$1; shift
  if [[ -n "$aside_slot" ]]; then sudo -n /usr/local/bin/iki-vm slot-run "$IKI_VM_RUN" "$aside_slot" "$dir" "$@"
  else (cd "$dir" && "$@"); fi
}
devci=(); [[ "$LONG" == *dev-ci* ]] && devci=(dev-ci dev_ci)
if [[ -n "$aside_slot" ]]; then
  echo "[gate] dev-ci in slot $aside_slot"
  (( ${#devci[@]} )) && run "${devci[@]}"
  in_turn plugin-examples plugin_examples other-suites other_suites server-tests server_tests
else
  in_turn plugin-examples plugin_examples other-suites other_suites server-tests server_tests "${devci[@]}"
fi
run vitest vitest
finish
end
