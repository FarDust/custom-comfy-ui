#!/bin/sh
set -eu
frontend="$1"
scratch="$2"
node="$3"
tools="$(dirname "$0")"
started="$(date -u +%s)"

node_check() {
  "$node" --no-experimental-webstorage --max-old-space-size=4096 "$@"
}
vue() {
  node_check "$frontend/node_modules/vue-tsc/bin/vue-tsc.js" "$@" --pretty false
}
check_project() {
  phase="$1"
  shift
  phase_start="$(date -u +%s)"
  status=0
  log="$scratch/$phase.diagnostics"
  vue "$@" --extendedDiagnostics > "$log" 2>&1 || status=$?
  elapsed="$(( $(date -u +%s) - phase_start ))"
  awk -v phase="$phase" -v status="$status" -v seconds="$elapsed" '
    $1 == "Files:" && NF == 2 && $2 ~ /^[0-9]+$/ && length($2) <= 8 { files=$2 }
    $1 == "Memory" && $2 == "used:" && NF == 3 && $3 ~ /^[0-9]+K$/ && length($3) <= 11 { memory=$3; sub(/K$/, "", memory) }
    END { printf "NCC_APP_REF_METRIC %s %d %d %d %d\n", phase, status, seconds, files, memory }' "$log"
  if [ -r /sys/fs/cgroup/memory.peak ] && [ -r /sys/fs/cgroup/memory.events ]; then
    current="$(cat /sys/fs/cgroup/memory.current)" || current=
    peak="$(cat /sys/fs/cgroup/memory.peak)" || peak=
    kills="$(awk '$1 == "oom_kill" {print $2}' /sys/fs/cgroup/memory.events)" || kills=
    case "$current:$peak:$kills" in
      *[!0-9:]*|:*|*::*|*:) ;;
      *) printf 'NCC_APP_REF_CGROUP %s %s %s %s\n' "$phase" "$current" "$peak" "$kills" ;;
    esac
  fi
  if [ "$status" -ne 0 ]; then cat "$log"; fi
  return "$status"
}

node_check "$tools/application-projects.cjs" prepare "$frontend" "$scratch" "$scratch/consumer.txt"
check_project browser -b "$scratch/browser-project.json"
vue --listFilesOnly --project "$scratch/browser-project.json" --tsBuildInfoFile "$scratch/browser-members.tsbuildinfo" > "$scratch/browser-members.txt"
vue --listFilesOnly --project "$scratch/auxiliary-project.json" --tsBuildInfoFile "$scratch/auxiliary-members.tsbuildinfo" > "$scratch/auxiliary-members.txt"
node_check "$tools/application-projects.cjs" verify "$frontend" "$scratch" "$scratch/browser-members.txt" "$scratch/auxiliary-members.txt"
check_project auxiliary --noEmit --project "$scratch/auxiliary-project.json"
printf 'NCC_APP_REF_COMPLETE %s\n' "$(( $(date -u +%s) - started ))"
