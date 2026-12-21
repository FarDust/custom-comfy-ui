#!/bin/sh
set -eu

frontend="$1"
scratch="$(mktemp -d "$2/app-mode-types.XXXXXXXX")"
node="$3"
tools="$(dirname "$0")"
design="$frontend/packages/design-system"
consumer="$frontend/tsconfig.app-mode-declarations.json"

node_check() {
  "$node" --no-experimental-webstorage --max-old-space-size=4096 "$@"
}
vue() {
  node_check "$frontend/node_modules/vue-tsc/bin/vue-tsc.js" "$@" --pretty false
}
guard() {
  mode="$1"
  shift
  node_check "$tools/declaration-guard.cjs" "$mode" "$frontend" "$scratch" "$@"
}
members() {
  vue --project "$1" --listFilesOnly --tsBuildInfoFile "$scratch/$2.tsbuildinfo" > "$scratch/$2.txt"
}

# Validate the upstream declarations before checking the full Vue application.
node_check "$tools/check-reference-outputs.cjs" "$frontend"
vue --project "$design/tsconfig.build.json" --emitDeclarationOnly --noEmitOnError \
  --outDir "$design/dist-app-mode-types" --tsBuildInfoFile "$scratch/producer.tsbuildinfo"
guard prepare "$tools/design-system-export-inventory.json"
closure="$scratch/strict-closure.json"
members "$closure" closure
guard closure "$scratch/closure.txt"
vue --project "$closure" --noEmit
members "$frontend/tsconfig.json" baseline
members "$consumer" consumer
guard consumer "$scratch/consumer.txt" "$scratch/baseline.txt"
vue --noEmit --project "$consumer" --tsBuildInfoFile "$scratch/application.tsbuildinfo"
guard consumer "$scratch/consumer.txt" "$scratch/baseline.txt"
