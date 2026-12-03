#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
project_dir=$(mktemp -d "${TMPDIR:-/tmp}/telemetry-postgres.XXXXXXXX")
suffix=$(printf '%s' "${project_dir##*.}" | tr '[:upper:]' '[:lower:]')
project="telemetry-postgres-$suffix"

compose() {
    docker compose --env-file /dev/null --file compose.postgres-test.yaml --project-name "$project" "$@"
}

cleanup() {
    local result=$? cleanup_result=0
    compose down --volumes --rmi local || cleanup_result=$?
    rmdir "$project_dir" || cleanup_result=$?
    if [[ $result == 0 ]]; then
        result=$cleanup_result
    fi
    exit "$result"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

compose build test
compose up -d --wait --wait-timeout 60 postgres
compose run --rm --no-deps -T test
