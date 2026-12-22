#!/bin/sh
set -eu

frontend="$1"
scratch="$(mktemp -d "$2/app-mode-types.XXXXXXXX")"
node="$3"
tools="$(dirname "$0")"
design="$frontend/packages/design-system"
consumer="$frontend/tsconfig.app-mode-declarations.json"

# The full application program needs more than 5 GiB of V8 old space and fits
# the 6 GiB sandbox at 5.5 GiB; as decided in docs/adr/comfyui_optional_reference_packaging_adr.md.
old_space=5632
node_check() {
  "$node" --no-experimental-webstorage "--max-old-space-size=$old_space" "$@"
}
vue() {
  node_check "$frontend/node_modules/vue-tsc/bin/vue-tsc.js" "$@" --pretty false
}
guard() {
  mode="$1"
  shift
  node_check "$tools/declaration-guard.cjs" "$mode" "$frontend" "$scratch" "$@"
}
stage() {
  label="$1"
  shift
  "$@" || {
    status=$?
    (printf 'NCC_FRONTEND_DECLARATION_FAILURE %s\n' "$label" >&2) || :
    return "$status"
  }
}
members() {
  vue --project "$1" --listFilesOnly --tsBuildInfoFile "$scratch/$2.tsbuildinfo" > "$scratch/$2.txt"
}

produce_declarations() {
  output="$design/dist-app-mode-types"
  [ ! -e "$output" ] && [ ! -L "$output" ] &&
    vue --project "$design/tsconfig.build.json" --emitDeclarationOnly --noEmitOnError \
      --outDir "$output" --tsBuildInfoFile "$scratch/producer.tsbuildinfo"
}

# Validate the upstream declarations before checking the full Vue application.
stage producer produce_declarations
stage guard-prepare guard prepare "$tools/design-system-export-inventory.json"
closure="$scratch/strict-closure.json"
stage closure-members members "$closure" closure
stage guard-closure guard closure "$scratch/closure.txt"
stage closure-check vue --project "$closure" --noEmit
stage baseline-members members "$frontend/tsconfig.json" baseline
stage application-members members "$consumer" consumer
stage guard-consumer guard consumer "$scratch/consumer.txt" "$scratch/baseline.txt"
stage application-check vue --noEmit --project "$consumer" --tsBuildInfoFile "$scratch/application.tsbuildinfo"
stage guard-readback guard consumer "$scratch/consumer.txt" "$scratch/baseline.txt"
