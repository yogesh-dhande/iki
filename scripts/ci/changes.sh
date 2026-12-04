#!/usr/bin/env bash
# Whether a change needs CI's code, server image and migration checks. A package README can be
# documentation for the code jobs and still be copied into the server build.
# Anything uncertain (a new branch, an unknown base, a manual run) runs all checks.
#
#   EVENT    push, pull_request, merge_group or workflow_dispatch
#   BASE     the commit the change is compared with: the push's `before`, the pull
#            request's or merge group's base
#   HEAD     the commit being checked
set -euo pipefail

# Documentation: Markdown, and anything under docs/. Not a plugin's or the template's
# files (their trees are checked, README included), and not a package's own source
# (the units' licence ships inside iki_spec).
is_docs() {
  case "$1" in
    plugins/* | examples/plugins/* | plugin-template/* | */src/*) return 1 ;;
    docs/* | *.md) return 0 ;;
    *) return 1 ;;
  esac
}

needs_server_image() {
  # Skip only paths known to be independent of the server image. New build
  # inputs run the gate without requiring a matching change to this script.
  case "$1" in
    docs/* | README.md | CODE_OF_CONDUCT.md | CONTRIBUTING.md | SECURITY.md) return 1 ;;
    deploy/dev/sso.py) return 1 ;;
    *) return 0 ;;
  esac
}

needs_migrations() {
  # Migrations exercise server models, database roles, deploy and plugin builds,
  # first-party manifests and fixtures, spec and codegen. Only omit known
  # independent paths; new dependencies and CI changes run the suites.
  case "$1" in
    .github/* | scripts/ci/*) return 0 ;;
    web/*) return 1 ;;
    *) ! is_docs "$1" ;;
  esac
}

needs_installer() {
  case "$1" in
    deploy/installer/* | deploy/helm/iki/* | scripts/ci/package_installer.py | \
      scripts/ci/test-installer-vm.sh | scripts/ci/installer-vm-guest.sh | \
      .github/workflows/installer-vm.yml | .github/workflows/release.yml) return 0 ;;
    *) return 1 ;;
  esac
}

changed_inputs() {
  case "${EVENT:-}" in
    push | pull_request | merge_group) ;;
    *) return ;;
  esac
  local base=${BASE:-} head=${HEAD:-} file
  if [[ -z "$base" || -z "$head" ]] || ! git cat-file -e "$base^{commit}" 2>/dev/null ||
    ! git cat-file -e "$head^{commit}" 2>/dev/null; then
    return
  fi
  changed_paths=$(mktemp)
  trap 'rm -f "$changed_paths"' EXIT
  # Treat moves as a removal and an addition, so a file moved out of the Docker
  # context still counts. NUL delimiters preserve paths with spaces or newlines.
  if ! git diff --no-renames --name-only -z "$base" "$head" > "$changed_paths" ||
    [[ ! -s "$changed_paths" ]]; then
    return
  fi
  code=false
  server_image=false
  migrations=false
  installer=false
  while IFS= read -r -d '' file; do
    if ! is_docs "$file"; then code=true; fi
    if needs_server_image "$file"; then server_image=true; fi
    if needs_migrations "$file"; then migrations=true; fi
    if needs_installer "$file"; then installer=true; fi
  done < "$changed_paths"
}

code=true
server_image=true
migrations=true
installer=true
changed_inputs
printf 'code=%s\nserver_image=%s\nmigrations=%s\ninstaller=%s\n' "$code" "$server_image" "$migrations" "$installer" |
  tee -a "${GITHUB_OUTPUT:-/dev/null}"
